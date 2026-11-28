"""FEMA National Risk Index, census-tract table, from a local CSV.

NRI downloads moved behind FEMA's RAPT site and the old direct URLs stopped working,
so this loader reads a file you download yourself (NRI_Table_CensusTracts_<State>.csv).
Version 1.20 renamed riverine flooding RFLD_* to IFLD_* (inland: pluvial + fluvial);
both spellings are accepted. A blank coastal value means no coastal exposure, so it is
stored as NULL, never as zero.
"""
from __future__ import annotations

import csv
from pathlib import Path

from .. import db


def _pick(rec: dict, *names):
    for n in names:
        if n in rec and rec[n] not in ("", None):
            try:
                return float(rec[n])
            except ValueError:
                return None
    return None


def load(conn, path: str, state_fips: str | None = None, version: str = "unknown") -> int:
    p = Path(path)
    with db.ingest(conn, "fema_nri_tract", str(p), {"state": state_fips, "version": version}) as log:
        data = p.read_bytes()
        log["sha256"] = db.sha256_bytes(data)
        rows = []
        for rec in csv.DictReader(data.decode("utf-8-sig").splitlines()):
            tract = str(rec.get("TRACTFIPS") or rec.get("TRACT_FIPS") or "").zfill(11)
            if state_fips and not tract.startswith(state_fips):
                continue
            rows.append({
                "tract_fips": tract,
                "ifld_eal_total": _pick(rec, "IFLD_EALT", "RFLD_EALT"),
                "ifld_afreq": _pick(rec, "IFLD_AFREQ", "RFLD_AFREQ"),
                "cfld_eal_total": _pick(rec, "CFLD_EALT"),
                "nri_version": version,
            })
        log["rows"] = db.upsert(conn, "raw.nri_tract", ["tract_fips"], rows)
    return log["rows"]
