# Methodology

## The question

Can a given data layer tell us which neighborhoods actually suffer flood losses? Not
"does it look plausible on a map," but: when we rank block groups by the layer, do the
high-ranked ones really have more paid flood insurance claims per home?

## Ground truth and exposure

- **Outcome:** FEMA National Flood Insurance Program claims with a paid amount above zero
  (building + contents + increased cost of compliance), from OpenFEMA's redacted
  `FimaNfipClaims` dataset, assigned to Census block groups.
- **Exposure:** ACS 5-year housing units (table B25001) per block group. The target is
  claims per 1,000 housing units, so a layer can't win simply by pointing at populous
  places.
- **Every unit counts.** Block groups with zero claims stay in the analysis. Dropping them
  makes every layer look better than it is.

Known limitation: NFIP claims only exist where people bought flood insurance, which is
concentrated in mapped flood zones. Housing units are a proxy denominator; policy-years
from OpenFEMA's `FimaNfipPolicies` would be the actuarially correct one and is the next
improvement.

## Pre-registration

The thresholds in `config/validation_gate.yaml` were written down before any layer was
scored and are not changed after seeing results. A layer must clear all four:

| Check | Threshold | Why |
|---|---|---|
| Spearman rank correlation, lower 95% bound | > 0.10 | the ordering has to agree, and not trivially |
| AUC (claim vs. no-claim block groups) | > 0.55 | better than a coin flip at separating them |
| Top-decile vs. bottom-decile lift, lower 95% bound | > 1.0 | the riskiest tenth really has more claims than the safest tenth |
| Share of paid losses in the top score decile | > 20% | the layer concentrates actual dollars, not just counts |

Verdicts: `PASS` (all four), `INVERSE` (Spearman interval entirely below zero: the layer
points the wrong way, which is a finding in itself), otherwise `NO_USABLE_SIGNAL`.

**Stopping rule:** a layer that fails is retired as a standalone flood signal. It is not
re-tuned until it passes, because a threshold you adjust after seeing the data isn't a
test anymore.

## Why county-blocked bootstrap

Neighboring block groups share rivers, terrain, and storms, so they aren't independent
observations. Resampling individual block groups would treat 7,000 correlated units as
7,000 independent ones and produce confidence intervals that are far too narrow.
Resampling whole counties keeps neighbors together, so the intervals reflect how much
the result depends on which places happened to be in the sample.

## When lift can't be trusted

Lift divides the top decile's claim rate by the bottom decile's. If the bottom decile has
almost no claims, that ratio explodes, and the interval can run from 1 to 200. Such an
interval says nothing. The gate reports it, marks it uninterpretable, and does not let it
count as a pass.

## Diagnostics

- **Between-tract share.** The fraction of block-group variation in claim rates that lies
  *between* census tracts. NRI publishes at tract grain, so a natural hypothesis for a
  failed NRI layer is that tract averages blur block-group signal. A share near 1.0 rules
  that out: almost all the variation is already between tracts.
- **Decile tables** show the shape of the relationship, which a single correlation can hide
  (for example, extremes separate while the middle is flat).

## Lessons from building it

- **Perils are orthogonal.** A "weather risk" score that blends hail, wind, and winter
  storms with flooding can rank places almost exactly backwards for flood, because the
  non-flood perils dominate in different regions. Score each peril separately.
- **Expected annual loss in dollars mixes hazard with building value.** Normalizing by
  exposure is necessary, and even then, dollars-at-risk and insured claims are not the
  same quantity.
- **Keep geometry in one CRS and don't transform indexed columns in a join.** Wrapping the
  indexed block-group geometry in `ST_Transform` inside a point-in-polygon join silently
  disables the GiST index. Removing it, and adding an explicit bounding-box (`&&`)
  pre-filter, took one join from 22 minutes to seconds.
- **Scope populations to the same geography as the target.** An early decile query mixed
  a national population base with state-level claims and produced a convincing, wrong
  gradient.
- **Write down what would make you stop before you start.** Several layers looked
  promising by eye and failed the battery.
