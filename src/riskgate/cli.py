"""riskgate: init | ingest | demo | build | validate | report"""
from __future__ import annotations

import argparse
import json

from . import build, db, gate, synthetic, validate
from .sources import acs, nfip, nri, storms, tiger


def _fmt(x, nd=3):
    return "  n/a" if x is None or x != x else f"{x:.{nd}f}"


def print_cards(cards):
    print(f"\n{'layer':<20}{'verdict':<18}{'spearman [95% CI]':<26}{'AUC':>6}{'lift [CI]':>22}{'capture':>9}")
    for c in cards:
        lift = f"{_fmt(c.lift, 2)} [{_fmt(c.lift_lo, 2)}, {_fmt(c.lift_hi, 2)}]" + ("" if c.lift_interpretable else "*")
        print(f"{c.layer:<20}{c.verdict:<18}{_fmt(c.spearman)} [{_fmt(c.spearman_lo)}, {_fmt(c.spearman_hi)}]"
              f"{'':<2}{_fmt(c.auc):>6}{lift:>22}{_fmt(c.paid_capture):>9}")
    if any(not c.lift_interpretable for c in cards):
        print("* lift interval too wide to interpret (near-empty bottom decile); cannot count as a pass")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="riskgate", description="Validate flood-risk layers against NFIP claims.")
    ap.add_argument("--db", help="Postgres URL (default: $DATABASE_URL)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create schemas and tables")

    ing = sub.add_parser("ingest", help="load public data for one state")
    ing.add_argument("source", choices=["tiger", "acs", "nfip", "nri", "storms"])
    ing.add_argument("--state-fips", default="37", help="two-digit state FIPS (default 37, North Carolina)")
    ing.add_argument("--state", default="NC", help="state abbreviation, for NFIP")
    ing.add_argument("--nri-csv", help="path to NRI_Table_CensusTracts_<State>.csv")
    ing.add_argument("--nri-version", default="1.20")
    ing.add_argument("--years", default="2015-2024", help="Storm Events years, e.g. 2015-2024")

    demo = sub.add_parser("demo", help="load a synthetic state with a known hazard (no network)")
    demo.add_argument("--seed", type=int, default=7)

    b = sub.add_parser("build", help="stage claims and housing, then score candidate layers")
    b.add_argument("--layers", nargs="*", choices=list(build.LAYERS))

    v = sub.add_parser("validate", help="run the pre-registered gate on every scored layer")
    v.add_argument("--grain", choices=["bg", "tract"], default="bg")
    v.add_argument("--layers", nargs="*")

    r = sub.add_parser("report", help="decile table and diagnostics for one layer")
    r.add_argument("layer")

    a = ap.parse_args(argv)
    conn = db.connect(a.db)

    if a.cmd == "init":
        db.init_schema(conn)
        print("schema ready")
    elif a.cmd == "ingest":
        if a.source == "tiger":
            n = tiger.load(conn, a.state_fips)
        elif a.source == "acs":
            n = acs.load(conn, a.state_fips)
        elif a.source == "nfip":
            n = nfip.load(conn, a.state)
        elif a.source == "nri":
            if not a.nri_csv:
                ap.error("--nri-csv is required (NRI downloads are no longer at a stable URL)")
            n = nri.load(conn, a.nri_csv, a.state_fips, a.nri_version)
        else:
            y0, y1 = (int(x) for x in a.years.split("-"))
            n = storms.load(conn, a.state_fips, range(y0, y1 + 1))
        print(f"{a.source}: {n} rows")
    elif a.cmd == "demo":
        print(json.dumps(synthetic.load(conn, a.seed), indent=2))
        print(json.dumps(build.stage(conn), indent=2))
    elif a.cmd == "build":
        print(json.dumps(build.stage(conn), indent=2))
        print(json.dumps(build.score(conn, a.layers), indent=2))
    elif a.cmd == "validate":
        print_cards(validate.run(conn, a.grain, a.layers))
    elif a.cmd == "report":
        rows = conn.execute(validate.UNITS_SQL["bg"], (a.layer, 1)).fetchall()
        unit, block, score, claims, paid, exposure = zip(*rows)
        print(f"{'decile':>6}{'units':>7}{'claims':>8}{'per 1k units':>14}{'paid share':>12}")
        for d in gate.decile_table(score, claims, exposure, paid):
            print(f"{d['decile']:>6}{d['units']:>7}{d['claims']:>8}{d['rate_per_1k']:>14.2f}{d['paid_share']:>12.1%}")
        rate = [c / e * 1000 for c, e in zip(claims, exposure)]
        share = gate.between_group_share(rate, [u[:11] for u in unit])
        print(f"\nbetween-tract share of block-group variance in claim rate: {share:.3f}")
        print("(near 1.0: most variation is between tracts, so tract-grain layers aren't the bottleneck)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
