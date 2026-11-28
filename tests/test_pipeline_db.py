"""End-to-end against a real PostGIS database. Skipped unless DATABASE_URL is set
(CI provides one through a postgis service container)."""
import os

import pytest

from riskgate import build, db, synthetic, validate

pytestmark = pytest.mark.skipif(not os.getenv("DATABASE_URL"), reason="needs DATABASE_URL pointing at PostGIS")


@pytest.fixture(scope="module")
def conn():
    c = db.connect()
    for s in ("meta", "tiger", "raw", "staged", "scored", "validation"):
        c.execute(f"DROP SCHEMA IF EXISTS {s} CASCADE")
    c.commit()
    db.init_schema(c)
    synthetic.load(c, seed=7)
    yield c
    c.close()


def test_every_paid_claim_lands_in_a_block_group(conn):
    stats = build.stage(conn)
    assert stats["match_rate"] == 1.0
    methods = dict(conn.execute("SELECT matched_by, COUNT(*) FROM staged.bg_nfip_claims GROUP BY 1").fetchall())
    assert set(methods) <= {"fips", "point_in_polygon"} and "point_in_polygon" in methods


def test_point_in_polygon_agrees_with_fips_codes(conn):
    # For claims that carry a FIPS code, the spatial join must put them in the same block group.
    bad = conn.execute("""
        SELECT COUNT(*) FROM raw.nfip_claims c JOIN tiger.bg b ON b.geom && c.geom AND ST_Contains(b.geom, c.geom)
        WHERE c.bg_fips IS NOT NULL AND c.bg_fips <> b.geoid""").fetchone()[0]
    assert bad == 0


def test_spatial_join_uses_the_index(conn):
    conn.execute("ANALYZE tiger.bg")
    plan = "\n".join(r[0] for r in conn.execute(
        "EXPLAIN SELECT b.geoid FROM raw.nfip_claims c JOIN tiger.bg b "
        "ON b.geom && c.geom AND ST_Contains(b.geom, c.geom)").fetchall())
    conn.execute("SET enable_seqscan = off")
    forced = "\n".join(r[0] for r in conn.execute(
        "EXPLAIN SELECT b.geoid FROM raw.nfip_claims c JOIN tiger.bg b "
        "ON b.geom && c.geom AND ST_Contains(b.geom, c.geom)").fetchall())
    conn.execute("RESET enable_seqscan")
    assert "bg_geom_gix" in plan or "bg_geom_gix" in forced


def test_rebuild_is_idempotent(conn):
    first = build.stage(conn)
    synthetic.load(conn, seed=7)          # reload the same data
    assert build.stage(conn) == first


def test_gate_recovers_known_layer_quality(conn):
    build.stage(conn)
    cards = {c.layer: c.verdict for c in validate.run(conn, "bg", config={**validate.load_config(),
             "bootstrap": {"replicates": 300, "seed": 1, "ci": 0.95, "block": "county"}})}
    assert cards == {"oracle_hazard": "PASS", "inverse_hazard": "INVERSE",
                     "random_noise": "NO_USABLE_SIGNAL", "all_perils_mix": "NO_USABLE_SIGNAL"}


def test_scorecard_is_append_only_and_provenance_logged(conn):
    before = conn.execute("SELECT COUNT(DISTINCT run_id) FROM validation.scorecard").fetchone()[0]
    validate.run(conn, "tract", ["oracle_hazard"], config={**validate.load_config(),
                 "bootstrap": {"replicates": 100, "seed": 1, "ci": 0.95, "block": "county"}})
    assert conn.execute("SELECT COUNT(DISTINCT run_id) FROM validation.scorecard").fetchone()[0] == before + 1
    assert conn.execute("SELECT COUNT(*) FROM meta.ingest_log WHERE status='ok'").fetchone()[0] >= 1


def test_real_data_layers_build_from_raw_tables(conn):
    # Tiny hand-made NRI and Storm Events rows exercise the production layer SQL.
    tract = conn.execute("SELECT LEFT(geoid, 11), statefp || countyfp FROM tiger.bg LIMIT 1").fetchone()
    db.upsert(conn, "raw.nri_tract", ["tract_fips"],
              [{"tract_fips": tract[0], "ifld_eal_total": 5000.0, "ifld_afreq": 0.4, "cfld_eal_total": None,
                "nri_version": "test"}])
    db.upsert(conn, "raw.storm_events", ["event_id"],
              [{"event_id": 1, "state_fips": "99", "county_fips": tract[1], "event_type": "Flash Flood",
                "begin_year": 2020, "damage_property": 1e4, "injuries": 0, "deaths": 0},
               {"event_id": 2, "state_fips": "99", "county_fips": tract[1], "event_type": "Hail",
                "begin_year": 2021, "damage_property": None, "injuries": 0, "deaths": 0}])
    conn.commit()
    counts = build.score(conn)
    assert counts["nri_ifld_eal"] >= 1 and counts["nri_eal_per_unit"] >= 1
    assert counts["storm_all_perils"] > 0 and counts["storm_flood_only"] > 0
