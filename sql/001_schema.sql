-- Layered warehouse: raw (as downloaded) -> staged (cleaned, aggregated to block groups)
-- -> scored (candidate risk layers) -> validation (gate results). meta tracks provenance.
-- Every load is an idempotent upsert, so any step can be re-run safely.

CREATE EXTENSION IF NOT EXISTS postgis;

CREATE SCHEMA IF NOT EXISTS meta;
CREATE SCHEMA IF NOT EXISTS tiger;
CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS staged;
CREATE SCHEMA IF NOT EXISTS scored;
CREATE SCHEMA IF NOT EXISTS validation;

-- One row per source pull: what, from where, how many rows, and a hash of the payload.
CREATE TABLE IF NOT EXISTS meta.ingest_log (
    id           BIGSERIAL PRIMARY KEY,
    source       TEXT NOT NULL,
    location     TEXT NOT NULL,      -- URL or local path
    params       JSONB NOT NULL DEFAULT '{}',
    rows_loaded  INTEGER,
    sha256       TEXT,
    started_at   TIMESTAMPTZ NOT NULL,
    finished_at  TIMESTAMPTZ,
    status       TEXT NOT NULL DEFAULT 'running',
    note         TEXT
);

-- Census TIGER block groups. Stored in the source CRS (NAD83, 4269) so the GiST index
-- is used directly; see docs/methodology.md for why we never ST_Transform this column in joins.
CREATE TABLE IF NOT EXISTS tiger.bg (
    geoid     TEXT PRIMARY KEY,          -- 12 digits: state(2) county(3) tract(6) bg(1)
    statefp   TEXT NOT NULL,
    countyfp  TEXT NOT NULL,
    tractce   TEXT NOT NULL,
    geom      geometry(MultiPolygon, 4269) NOT NULL
);
CREATE INDEX IF NOT EXISTS bg_geom_gix ON tiger.bg USING GIST (geom);

CREATE TABLE IF NOT EXISTS raw.nfip_claims (
    claim_id           TEXT PRIMARY KEY,
    state              TEXT,
    year_of_loss       INTEGER,
    rated_flood_zone   TEXT,
    latitude           DOUBLE PRECISION,
    longitude          DOUBLE PRECISION,
    bg_fips            TEXT,             -- used directly when the source provides it
    tract_fips         TEXT,
    paid_building      NUMERIC,
    paid_contents      NUMERIC,
    paid_icc           NUMERIC,
    geom               geometry(Point, 4269)
);
CREATE INDEX IF NOT EXISTS nfip_geom_gix ON raw.nfip_claims USING GIST (geom);

CREATE TABLE IF NOT EXISTS raw.acs_housing (
    geoid          TEXT PRIMARY KEY,
    housing_units  INTEGER NOT NULL,
    acs_year       INTEGER NOT NULL
);

-- FEMA National Risk Index, census-tract grain. Inland flooding columns were renamed
-- RFLD_* -> IFLD_* in v1.20; the loader accepts either.
CREATE TABLE IF NOT EXISTS raw.nri_tract (
    tract_fips     TEXT PRIMARY KEY,
    ifld_eal_total NUMERIC,     -- expected annual loss, dollars
    ifld_afreq     NUMERIC,     -- annualized event frequency
    cfld_eal_total NUMERIC,     -- coastal; NULL means no coastal exposure (not zero)
    nri_version    TEXT
);

CREATE TABLE IF NOT EXISTS raw.storm_events (
    event_id         BIGINT PRIMARY KEY,
    state_fips       TEXT NOT NULL,
    county_fips      TEXT NOT NULL,     -- 5 digits
    event_type       TEXT NOT NULL,
    begin_year       INTEGER NOT NULL,
    damage_property  NUMERIC,
    injuries         INTEGER,
    deaths           INTEGER
);

CREATE TABLE IF NOT EXISTS staged.bg_nfip_claims (
    geoid      TEXT PRIMARY KEY,
    claims     INTEGER NOT NULL,
    paid       NUMERIC NOT NULL,
    matched_by TEXT NOT NULL     -- 'fips' or 'point_in_polygon'
);

CREATE TABLE IF NOT EXISTS staged.bg_housing (
    geoid          TEXT PRIMARY KEY,
    housing_units  INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS scored.bg_layer (
    layer   TEXT NOT NULL,
    geoid   TEXT NOT NULL,
    score   DOUBLE PRECISION,
    PRIMARY KEY (layer, geoid)
);

-- Append-only: a scorecard row is never edited. A new run gets a new run_id.
CREATE TABLE IF NOT EXISTS validation.scorecard (
    run_id        TEXT NOT NULL,
    layer         TEXT NOT NULL,
    grain         TEXT NOT NULL,
    n_units       INTEGER, n_blocks INTEGER,
    spearman      DOUBLE PRECISION, spearman_lo DOUBLE PRECISION, spearman_hi DOUBLE PRECISION,
    auc           DOUBLE PRECISION, auc_lo DOUBLE PRECISION, auc_hi DOUBLE PRECISION,
    somers_d      DOUBLE PRECISION,
    lift          DOUBLE PRECISION, lift_lo DOUBLE PRECISION, lift_hi DOUBLE PRECISION,
    lift_interpretable BOOLEAN,
    paid_capture  DOUBLE PRECISION,
    checks        JSONB,
    verdict       TEXT NOT NULL,
    gate_config   JSONB NOT NULL,
    ran_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, layer, grain)
);
