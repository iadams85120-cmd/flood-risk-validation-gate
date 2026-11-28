"""Run every scored layer through the gate and append the results to validation.scorecard."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import numpy as np
import yaml

from . import gate

CONFIG = Path(__file__).resolve().parents[2] / "config" / "validation_gate.yaml"

# Every block group with housing counts, whether or not it had a claim. Leaving out the
# zero-claim units would make every layer look better than it is.
UNITS_SQL = {
    "bg": """
        SELECT s.geoid AS unit, LEFT(s.geoid, 5) AS block, s.score,
               COALESCE(c.claims, 0) AS claims, COALESCE(c.paid, 0) AS paid, h.housing_units AS exposure
        FROM scored.bg_layer s
        JOIN staged.bg_housing h USING (geoid)
        LEFT JOIN staged.bg_nfip_claims c USING (geoid)
        WHERE s.layer = %s AND h.housing_units >= %s""",
    "tract": """
        SELECT LEFT(s.geoid, 11) AS unit, LEFT(s.geoid, 5) AS block, AVG(s.score) AS score,
               SUM(COALESCE(c.claims, 0)) AS claims, SUM(COALESCE(c.paid, 0)) AS paid,
               SUM(h.housing_units) AS exposure
        FROM scored.bg_layer s
        JOIN staged.bg_housing h USING (geoid)
        LEFT JOIN staged.bg_nfip_claims c USING (geoid)
        WHERE s.layer = %s AND h.housing_units >= %s
        GROUP BY 1, 2""",
}


def load_config(path: str | Path = CONFIG) -> dict:
    return yaml.safe_load(Path(path).read_text())


def run(conn, grain: str = "bg", layers: list[str] | None = None, config: dict | None = None,
        run_id: str | None = None) -> list[gate.Scorecard]:
    cfg = config or load_config()
    th = gate.Thresholds.from_config(cfg)
    boot = cfg["bootstrap"]
    min_hu = cfg["target"]["min_housing_units"]
    run_id = run_id or uuid.uuid4().hex[:12]
    names = layers or [r[0] for r in conn.execute("SELECT DISTINCT layer FROM scored.bg_layer ORDER BY 1")]
    cards = []
    for name in names:
        rows = conn.execute(UNITS_SQL[grain], (name, min_hu)).fetchall()
        if not rows:
            continue
        _, block, score, claims, paid, exposure = (np.array(c) for c in zip(*rows))
        card = gate.evaluate(name, score.astype(float), claims.astype(float), paid.astype(float),
                             exposure.astype(float), block, th, boot["replicates"], boot["seed"], boot["ci"])
        conn.execute(
            """INSERT INTO validation.scorecard (run_id, layer, grain, n_units, n_blocks, spearman, spearman_lo,
               spearman_hi, auc, auc_lo, auc_hi, somers_d, lift, lift_lo, lift_hi, lift_interpretable,
               paid_capture, checks, verdict, gate_config)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (run_id, name, grain, card.n_units, card.n_blocks, *(_f(x) for x in (
                card.spearman, card.spearman_lo, card.spearman_hi, card.auc, card.auc_lo, card.auc_hi,
                card.somers_d, card.lift, card.lift_lo, card.lift_hi)),
             card.lift_interpretable, _f(card.paid_capture), json.dumps(card.checks), card.verdict, json.dumps(cfg)))
        cards.append(card)
    conn.commit()
    return cards


def _f(x):
    return None if x is None or not np.isfinite(x) else float(x)
