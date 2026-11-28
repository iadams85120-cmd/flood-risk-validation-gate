"""A synthetic state with a known hazard, so the whole pipeline can run offline and the
gate can be checked against layers whose true quality we already know.

Geography is a grid: counties are 4x4 blocks of tracts, tracts are 2x2 blocks of block
groups. A smooth latent flood hazard drives claims. Candidate layers are built from it:

  * oracle_hazard   - the hazard itself plus measurement noise      -> should PASS
  * inverse_hazard  - the hazard flipped                             -> should be INVERSE
  * random_noise    - unrelated to the hazard                        -> NO_USABLE_SIGNAL
  * all_perils_mix  - flood hazard diluted by a stronger, unrelated
                      wind/winter signal (how a blended weather score
                      behaves)                                        -> should fail
"""
from __future__ import annotations

import numpy as np
from shapely.geometry import MultiPolygon, box

STATE = "99"   # not a real state FIPS, so synthetic rows can never be mistaken for real ones


def make(seed: int = 7, counties_x: int = 6, counties_y: int = 5) -> dict:
    rng = np.random.default_rng(seed)
    tracts_per_side, bgs_per_side = 4, 2
    nx, ny = counties_x * tracts_per_side * bgs_per_side, counties_y * tracts_per_side * bgs_per_side
    cell = 0.05  # degrees

    # Smooth hazard: a "coastal" gradient plus a few river-like hot spots plus noise.
    xs, ys = np.meshgrid(np.arange(nx), np.arange(ny), indexing="ij")
    coast = (xs / nx) * 2.0
    rivers = sum(np.exp(-((xs - cx) ** 2 + (ys - cy) ** 2) / (2 * 3.0 ** 2)) * 1.5
                 for cx, cy in rng.uniform([0, 0], [nx, ny], size=(4, 2)))
    hazard = coast + rivers + rng.normal(0, 0.35, (nx, ny))
    wind = (1 - ys / ny) * 3.0 + rng.normal(0, 0.35, (nx, ny))  # unrelated peril, inland-heavy

    bgs, claims, layers = [], [], {k: {} for k in ("oracle_hazard", "inverse_hazard", "random_noise", "all_perils_mix")}
    housing = {}
    cid = 0
    for i in range(nx):
        for j in range(ny):
            cty = (i // (tracts_per_side * bgs_per_side)) * counties_y + j // (tracts_per_side * bgs_per_side) + 1
            tract = (i // bgs_per_side) * 100 + (j // bgs_per_side)
            bgnum = (i % bgs_per_side) * bgs_per_side + (j % bgs_per_side) + 1
            geoid = f"{STATE}{cty:03d}{tract:06d}{bgnum % 10}"
            x0, y0 = -80.0 + i * cell, 35.0 + j * cell
            bgs.append({"geoid": geoid, "statefp": STATE, "countyfp": f"{cty:03d}",
                        "tractce": f"{tract:06d}", "geom": MultiPolygon([box(x0, y0, x0 + cell, y0 + cell)]).wkb})
            hu = int(rng.integers(150, 1600))
            housing[geoid] = hu
            h = hazard[i, j]
            n_claims = rng.poisson(hu * 0.0015 * np.exp(1.1 * (h - 1.5)))
            for _ in range(n_claims):
                cid += 1
                lon, lat = rng.uniform(x0, x0 + cell), rng.uniform(y0, y0 + cell)
                paid = float(np.round(rng.lognormal(10.2, 0.9), 2))
                # Half the claims arrive already coded to a block group, half need point-in-polygon.
                claims.append({"claim_id": f"SYN{cid:07d}", "state": "ZZ", "year_of_loss": int(rng.integers(2000, 2025)),
                               "rated_flood_zone": "AE" if h > 2 else "X", "latitude": lat, "longitude": lon,
                               "bg_fips": geoid if cid % 2 else None, "tract_fips": None,
                               "paid_building": paid, "paid_contents": 0.0, "paid_icc": 0.0,
                               "geom": f"POINT({lon} {lat})"})
            layers["oracle_hazard"][geoid] = h + rng.normal(0, 0.3)
            layers["inverse_hazard"][geoid] = -h + rng.normal(0, 0.3)
            layers["random_noise"][geoid] = rng.normal()
            layers["all_perils_mix"][geoid] = 0.25 * h + wind[i, j]
    return {"bg": bgs, "claims": claims, "housing": housing, "layers": layers}


def load(conn, seed: int = 7) -> dict:
    from . import db
    d = make(seed)
    with db.ingest(conn, "synthetic", f"synthetic://seed/{seed}", {"seed": seed}) as log:
        db.upsert(conn, "tiger.bg", ["geoid"], d["bg"], geom={"geom": "ST_SetSRID(ST_GeomFromWKB(%s), 4269)"})
        db.upsert(conn, "raw.nfip_claims", ["claim_id"], d["claims"], geom={"geom": "ST_GeomFromText(%s, 4269)"})
        db.upsert(conn, "raw.acs_housing", ["geoid"],
                  [{"geoid": g, "housing_units": hu, "acs_year": 0} for g, hu in d["housing"].items()])
        log["rows"] = len(d["bg"]) + len(d["claims"])
    for name, scores in d["layers"].items():
        conn.execute("DELETE FROM scored.bg_layer WHERE layer=%s", (name,))
        db.upsert(conn, "scored.bg_layer", ["layer", "geoid"],
                  [{"layer": name, "geoid": g, "score": float(s)} for g, s in scores.items()])
    conn.commit()
    return {"block_groups": len(d["bg"]), "claims": len(d["claims"]), "layers": list(d["layers"])}
