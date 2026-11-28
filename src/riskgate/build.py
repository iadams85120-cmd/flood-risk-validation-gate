"""raw -> staged -> scored, all in SQL so the logic is inspectable and re-runnable."""
from __future__ import annotations

STAGE_CLAIMS = """
TRUNCATE staged.bg_nfip_claims;

-- 1) Claims the source already coded to a block group.
-- 2) Everything else: point-in-polygon. The && operator lets the planner use the GiST
--    index on tiger.bg.geom as a bounding-box pre-filter before the exact ST_Contains test.
--    Both columns are stored in EPSG:4269, so nothing is transformed inside the join;
--    wrapping the indexed column in ST_Transform here once turned this from seconds into
--    22 minutes because the index could no longer be used.
WITH matched AS (
    SELECT c.bg_fips AS geoid, c.claim_id,
           COALESCE(c.paid_building,0) + COALESCE(c.paid_contents,0) + COALESCE(c.paid_icc,0) AS paid,
           'fips' AS matched_by
    FROM raw.nfip_claims c
    JOIN tiger.bg b ON b.geoid = c.bg_fips
  UNION ALL
    SELECT b.geoid, c.claim_id,
           COALESCE(c.paid_building,0) + COALESCE(c.paid_contents,0) + COALESCE(c.paid_icc,0),
           'point_in_polygon'
    FROM raw.nfip_claims c
    JOIN tiger.bg b ON b.geom && c.geom AND ST_Contains(b.geom, c.geom)
    WHERE (c.bg_fips IS NULL OR c.bg_fips NOT IN (SELECT geoid FROM tiger.bg))
      AND c.geom IS NOT NULL
)
INSERT INTO staged.bg_nfip_claims (geoid, claims, paid, matched_by)
SELECT geoid, COUNT(*), SUM(paid),
       CASE WHEN bool_and(matched_by = 'fips') THEN 'fips' ELSE 'point_in_polygon' END
FROM matched
WHERE paid > 0               -- a claim counts as a loss only if something was paid
GROUP BY geoid;
"""

STAGE_HOUSING = """
INSERT INTO staged.bg_housing (geoid, housing_units)
SELECT a.geoid, a.housing_units FROM raw.acs_housing a JOIN tiger.bg b USING (geoid)
ON CONFLICT (geoid) DO UPDATE SET housing_units = EXCLUDED.housing_units;
"""

# Candidate layers. Each one is a score per block group; higher should mean more flood risk.
LAYERS = {
    # NOAA Storm Events, all perils: what a general "weather risk" composite looks like.
    "storm_all_perils": """
        SELECT b.geoid, COUNT(e.event_id)::float / NULLIF(COUNT(DISTINCT e.begin_year), 0)
        FROM tiger.bg b LEFT JOIN raw.storm_events e ON e.county_fips = b.statefp || b.countyfp
        GROUP BY b.geoid""",
    # NOAA Storm Events, flood-type events only.
    "storm_flood_only": """
        SELECT b.geoid, COUNT(e.event_id)::float / NULLIF((SELECT COUNT(DISTINCT begin_year) FROM raw.storm_events), 0)
        FROM tiger.bg b LEFT JOIN raw.storm_events e
          ON e.county_fips = b.statefp || b.countyfp
         AND e.event_type IN ('Flood', 'Flash Flood', 'Heavy Rain', 'Coastal Flood')
        GROUP BY b.geoid""",
    # FEMA NRI inland flood expected annual loss (dollars), tract value given to each BG in it.
    "nri_ifld_eal": """
        SELECT b.geoid, n.ifld_eal_total FROM tiger.bg b
        JOIN raw.nri_tract n ON n.tract_fips = LEFT(b.geoid, 11)""",
    # FEMA NRI inland flood annualized frequency.
    "nri_ifld_afreq": """
        SELECT b.geoid, n.ifld_afreq FROM tiger.bg b
        JOIN raw.nri_tract n ON n.tract_fips = LEFT(b.geoid, 11)""",
    # Same EAL, normalized by the tract's housing units, to separate hazard from building value.
    "nri_eal_per_unit": """
        WITH t AS (SELECT LEFT(geoid, 11) AS tract, SUM(housing_units) AS hu
                   FROM staged.bg_housing GROUP BY 1)
        SELECT b.geoid, n.ifld_eal_total / NULLIF(t.hu, 0) FROM tiger.bg b
        JOIN raw.nri_tract n ON n.tract_fips = LEFT(b.geoid, 11)
        JOIN t ON t.tract = LEFT(b.geoid, 11)""",
}


def stage(conn) -> dict:
    conn.execute(STAGE_CLAIMS)
    conn.execute(STAGE_HOUSING)
    conn.commit()
    claims = conn.execute("SELECT COUNT(*), COALESCE(SUM(claims),0) FROM staged.bg_nfip_claims").fetchone()
    raw = conn.execute("SELECT COUNT(*) FROM raw.nfip_claims WHERE "
                       "COALESCE(paid_building,0)+COALESCE(paid_contents,0)+COALESCE(paid_icc,0) > 0").fetchone()[0]
    return {"bgs_with_claims": claims[0], "claims_matched": int(claims[1]), "paid_claims_raw": raw,
            "match_rate": round(claims[1] / raw, 4) if raw else None}


def score(conn, layers: list[str] | None = None) -> dict:
    out = {}
    for name in layers or LAYERS:
        conn.execute("DELETE FROM scored.bg_layer WHERE layer = %s", (name,))
        n = conn.execute(f"INSERT INTO scored.bg_layer (layer, geoid, score) "
                         f"SELECT %s, geoid, s FROM ({LAYERS[name]}) q(geoid, s) WHERE s IS NOT NULL",
                         (name,)).rowcount
        out[name] = n
    conn.commit()
    return out
