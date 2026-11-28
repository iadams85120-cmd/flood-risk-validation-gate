# flood-risk-validation-gate

Before a risk score gets used, it should have to prove it tracks real losses.

`riskgate` loads public flood data into a layered PostGIS warehouse, builds candidate
flood-risk layers for every Census block group in a state, and tests each one against
FEMA flood insurance claims using thresholds written down **before** any layer was
scored. Layers that clear every threshold pass. Layers that don't are retired, and the
scorecard says exactly why.

It also ships with a synthetic state whose true hazard is known, so you can watch the
gate sort good, useless, and backwards layers correctly without downloading anything:

```
$ docker compose up -d && riskgate init && riskgate demo && riskgate validate

layer               verdict           spearman [95% CI]            AUC             lift [CI]  capture
all_perils_mix      NO_USABLE_SIGNAL  0.051 [-0.101, 0.186]   0.518     1.57 [0.74, 2.75]    0.127
inverse_hazard      INVERSE           -0.507 [-0.567, -0.414]   0.276     0.08 [0.06, 0.13]    0.021
oracle_hazard       PASS              0.505 [0.409, 0.563]   0.721   10.72 [6.91, 14.75]    0.289
random_noise        NO_USABLE_SIGNAL  0.005 [-0.040, 0.049]   0.488     1.33 [1.04, 1.56]    0.097
```

`all_perils_mix` is the interesting one: it contains the real flood signal, diluted by a
stronger unrelated peril, the way a general "weather risk" composite does. It fails.

## Pipeline

```mermaid
flowchart LR
    subgraph raw
      T[TIGER block groups]
      A[ACS housing units]
      N[OpenFEMA NFIP claims]
      R[FEMA NRI tracts]
      S[NOAA Storm Events]
    end
    N -->|FIPS code or point-in-polygon| C[staged.bg_nfip_claims]
    A --> H[staged.bg_housing]
    T --> C
    S --> L[scored.bg_layer<br/>candidate layers]
    R --> L
    H --> L
    L --> G{Pre-registered gate<br/>county-blocked bootstrap}
    C --> G
    H --> G
    G --> V[validation.scorecard<br/>append-only]
    M[(meta.ingest_log<br/>provenance)] -.- raw
```

- **Layered schemas.** `raw` holds data as downloaded, `staged` holds it cleaned and
  aggregated to block groups, `scored` holds candidate layers, and `validation` holds
  results. Every load is an idempotent upsert, so any step can be re-run.
- **Provenance.** Every pull writes a `meta.ingest_log` row: source, URL or path,
  parameters, row count, SHA-256 of the payload, and whether it succeeded.
- **Claims to block groups.** Claims that arrive with a block group FIPS code are used
  directly. The rest are placed by point-in-polygon, with an explicit bounding-box
  pre-filter so the GiST index is used (a test checks the plan).
- **Every unit counts.** Block groups with zero claims stay in the denominator.
- **Append-only scorecard.** Each validation run gets its own `run_id` and stores the
  exact gate configuration it was judged against.

## The gate

Defined in [`config/validation_gate.yaml`](config/validation_gate.yaml) and explained in
[`docs/methodology.md`](docs/methodology.md). A layer must clear all four:

| Check | Pass if |
|---|---|
| Spearman correlation with claims per 1,000 homes | lower 95% bound > 0.10 |
| AUC, claim vs. no-claim block groups | > 0.55 |
| Top-decile vs. bottom-decile lift | lower 95% bound > 1.0, and the interval is interpretable |
| Share of paid losses in the top score decile | > 20% |

Confidence intervals come from a **county-blocked bootstrap**: whole counties are
resampled, so neighboring block groups that share a river can't make a layer look more
certain than it is. A layer whose correlation interval sits entirely below zero is
labeled `INVERSE`, because pointing the wrong way is a finding in its own right.

## Candidate layers (real data)

| Layer | Built from |
|---|---|
| `storm_all_perils` | NOAA Storm Events per county-year, every event type |
| `storm_flood_only` | NOAA Storm Events, flood-type events only |
| `nri_ifld_eal` | FEMA National Risk Index inland flood expected annual loss (tract) |
| `nri_ifld_afreq` | FEMA NRI inland flood annualized frequency (tract) |
| `nri_eal_per_unit` | NRI expected annual loss per housing unit (separates hazard from building value) |

Adding a layer is one SQL query in [`src/riskgate/build.py`](src/riskgate/build.py).

## What happened when I ran this on North Carolina

This project is a rebuild of an analysis I ran on North Carolina: 109,539 NFIP claims
(99.4% placed into block groups), about 7,100 block groups, and the FEMA NRI v1.20
tract table. None of the public candidate layers passed:

- **Storm Events, all perils:** nearly monotonically *inverse*. The lowest-scoring decile
  had roughly 16 times the claims of the highest. Inland hail, wind, and winter storms
  dominate the score, while flood claims concentrate on the coastal plain. Splitting the
  score into sub-scores didn't rescue it.
- **NRI expected annual loss:** no monotonic gradient at block-group level, either in raw
  dollars or per housing unit. The dollar figure mixes hazard with building value.
- **NRI annualized frequency:** Spearman -0.184 (county-blocked 95% CI -0.266 to -0.040),
  AUC 0.359, top-decile capture 12%. Verdict: `NO_USABLE_SIGNAL`, then retired.
- **Diagnostics:** the between-tract share of block-group variation was 0.972, which ruled
  out "tract resolution is blurring the signal" as the explanation. The leading
  hypothesis became a mismatch between the hazard NRI models (inland rainfall flooding)
  and where insured losses actually concentrate (mapped flood zones).

The useful result wasn't a score; it was knowing which scores not to trust, and why,
before anyone relied on them. Rerunning this repo should reproduce the direction of
these findings; exact values depend on data vintages.

## Quick start

```bash
git clone https://github.com/iadams85120-cmd/flood-risk-validation-gate.git
cd flood-risk-validation-gate
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
docker compose up -d                      # PostGIS on 127.0.0.1:5432
export DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5432/riskgate

riskgate init
riskgate demo && riskgate validate        # synthetic, offline
riskgate report oracle_hazard             # decile table + between-tract share
pytest                                    # database tests run when DATABASE_URL is set
```

### Real data (North Carolina shown; any state works)

```bash
riskgate ingest tiger  --state-fips 37
riskgate ingest acs    --state-fips 37            # optional: export CENSUS_API_KEY
riskgate ingest nfip   --state NC                 # pages through OpenFEMA
riskgate ingest storms --state-fips 37 --years 2015-2024
riskgate ingest nri    --state-fips 37 --nri-csv NRI_Table_CensusTracts_NorthCarolina.csv
riskgate build
riskgate validate                 # block-group grain
riskgate validate --grain tract   # tract grain
```

The NRI table has to be downloaded by hand: FEMA moved NRI downloads behind its RAPT
site and the old direct links stopped working. In v1.20, riverine flooding columns were
renamed `RFLD_*` to `IFLD_*`; the loader accepts both.

## Project layout

```
config/validation_gate.yaml   pre-registered thresholds and bootstrap settings
sql/001_schema.sql            meta, tiger, raw, staged, scored, validation schemas
src/riskgate/
  sources/                    TIGER, ACS, OpenFEMA NFIP, FEMA NRI, NOAA Storm Events loaders
  build.py                    staging (claims to block groups) and candidate layers, in SQL
  gate.py                     metrics, county-blocked bootstrap, verdicts, diagnostics
  validate.py                 runs the gate per layer, writes the scorecard
  synthetic.py                synthetic state with a known hazard
  db.py                       connection, idempotent upserts, provenance logging
  cli.py                      riskgate command
docs/methodology.md           why each design choice was made
tests/                        gate statistics, loader parsing, end-to-end PostGIS tests
```

## Limitations and next steps

- Housing units stand in for insured exposure. OpenFEMA's `FimaNfipPolicies` would give
  policy-years, the actuarially correct denominator.
- The most promising untested layer is a block-group-native hazard: the share of each
  block group inside FEMA's mapped Special Flood Hazard Area (NFHL), plus minimum
  elevation.
- Splitting claims by rated flood zone (SFHA vs. zone X) would test the insured-peril
  mismatch directly.
- The real-data loaders follow the published formats of each source; field names in
  OpenFEMA have changed before, so the NFIP loader reads them defensively.

## License

MIT
