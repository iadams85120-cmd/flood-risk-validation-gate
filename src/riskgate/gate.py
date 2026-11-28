"""The validation battery.

Given one row per geographic unit (a block group or tract) with a candidate score,
an observed outcome (paid flood insurance claims), an exposure denominator (housing
units), and a block id (county), compute four effect sizes with county-blocked
bootstrap confidence intervals and compare them to pre-registered thresholds.

Pure numpy/scipy so it can be tested without a database.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
from scipy.stats import rankdata

PASS, INVERSE, NO_SIGNAL = "PASS", "INVERSE", "NO_USABLE_SIGNAL"


@dataclass
class Thresholds:
    spearman_ci_lower_gt: float = 0.10
    auc_gt: float = 0.55
    top_decile_lift_ci_lower_gt: float = 1.0
    top_decile_paid_capture_gt: float = 0.20
    max_lift_ci_ratio: float = 20.0

    @classmethod
    def from_config(cls, cfg: dict) -> "Thresholds":
        t = cfg["thresholds"]
        return cls(t["spearman_ci_lower_gt"], t["auc_gt"], t["top_decile_lift_ci_lower_gt"],
                   t["top_decile_paid_capture_gt"], cfg.get("lift_interpretability", {}).get("max_ci_ratio", 20.0))


@dataclass
class Scorecard:
    layer: str
    n_units: int
    n_blocks: int
    spearman: float
    spearman_lo: float
    spearman_hi: float
    auc: float
    auc_lo: float
    auc_hi: float
    somers_d: float
    lift: float
    lift_lo: float
    lift_hi: float
    lift_interpretable: bool
    paid_capture: float
    checks: dict
    verdict: str

    def as_dict(self) -> dict:
        return asdict(self)


# ------------------------------------------------------------------ metrics

def spearman(x: np.ndarray, y: np.ndarray) -> float:
    if len(x) < 3 or np.ptp(x) == 0 or np.ptp(y) == 0:
        return float("nan")
    rx, ry = rankdata(x), rankdata(y)
    return float(np.corrcoef(rx, ry)[0, 1])


def auc(score: np.ndarray, positive: np.ndarray) -> float:
    """Probability a random unit WITH claims outscores a random unit WITHOUT (Mann-Whitney)."""
    pos, neg = positive.sum(), (~positive).sum()
    if pos == 0 or neg == 0:
        return float("nan")
    ranks = rankdata(score)
    return float((ranks[positive].sum() - pos * (pos + 1) / 2) / (pos * neg))


def _deciles(score: np.ndarray) -> np.ndarray:
    # rank-based so ties don't pile into one decile
    r = rankdata(score, method="ordinal")
    return np.minimum((r - 1) * 10 // len(score), 9)


def top_bottom_lift(score, claims, exposure) -> float:
    d = _deciles(score)
    top = claims[d == 9].sum() / max(exposure[d == 9].sum(), 1e-9)
    bot = claims[d == 0].sum() / max(exposure[d == 0].sum(), 1e-9)
    if bot <= 0:
        return float("inf") if top > 0 else float("nan")
    return float(top / bot)


def top_decile_capture(score, paid) -> float:
    total = paid.sum()
    if total <= 0:
        return float("nan")
    return float(paid[_deciles(score) == 9].sum() / total)


# ------------------------------------------------------------------ bootstrap

def _block_bootstrap(blocks: np.ndarray, replicates: int, rng: np.random.Generator):
    """Yield index arrays built by resampling whole blocks (counties) with replacement."""
    uniq = np.unique(blocks)
    members = {b: np.flatnonzero(blocks == b) for b in uniq}
    for _ in range(replicates):
        picked = rng.choice(uniq, size=len(uniq), replace=True)
        yield np.concatenate([members[b] for b in picked])


def _ci(values, level):
    v = np.asarray([x for x in values if np.isfinite(x)])
    if len(v) == 0:
        return float("nan"), float("nan")
    a = (1 - level) / 2
    return float(np.quantile(v, a)), float(np.quantile(v, 1 - a))


def evaluate(layer: str, score, claims, paid, exposure, blocks, thresholds: Thresholds,
             replicates: int = 1000, seed: int = 0, ci: float = 0.95) -> Scorecard:
    score, claims, paid, exposure = (np.asarray(a, dtype=float) for a in (score, claims, paid, exposure))
    blocks = np.asarray(blocks)
    keep = np.isfinite(score) & (exposure > 0)
    score, claims, paid, exposure, blocks = score[keep], claims[keep], paid[keep], exposure[keep], blocks[keep]
    rate = claims / exposure * 1000.0
    has_claim = claims > 0

    rho = spearman(score, rate)
    a = auc(score, has_claim)
    lift = top_bottom_lift(score, claims, exposure)
    capture = top_decile_capture(score, paid)

    rng = np.random.default_rng(seed)
    boots = {"rho": [], "auc": [], "lift": []}
    for idx in _block_bootstrap(blocks, replicates, rng):
        boots["rho"].append(spearman(score[idx], rate[idx]))
        boots["auc"].append(auc(score[idx], has_claim[idx]))
        boots["lift"].append(top_bottom_lift(score[idx], claims[idx], exposure[idx]))
    rho_lo, rho_hi = _ci(boots["rho"], ci)
    auc_lo, auc_hi = _ci(boots["auc"], ci)
    lift_lo, lift_hi = _ci(boots["lift"], ci)

    # Lift is only meaningful if the bottom decile reliably has claims: the point estimate
    # must be finite, nearly every replicate must be finite, and the interval not absurdly wide.
    finite_share = float(np.mean(np.isfinite(boots["lift"]))) if boots["lift"] else 0.0
    lift_ok = bool(np.isfinite(lift) and finite_share >= 0.95 and np.isfinite(lift_lo) and lift_lo > 0
                   and lift_hi / lift_lo <= thresholds.max_lift_ci_ratio)

    checks = {
        "spearman_ci_lower": bool(rho_lo > thresholds.spearman_ci_lower_gt),
        "auc": bool(a > thresholds.auc_gt),
        "top_decile_lift_ci_lower": bool(lift_ok and lift_lo > thresholds.top_decile_lift_ci_lower_gt),
        "top_decile_paid_capture": bool(capture > thresholds.top_decile_paid_capture_gt),
    }
    if all(checks.values()):
        verdict = PASS
    elif np.isfinite(rho_hi) and rho_hi < 0:
        verdict = INVERSE  # confidently pointing the wrong way, which is its own finding
    else:
        verdict = NO_SIGNAL

    return Scorecard(layer, int(keep.sum()), int(len(np.unique(blocks))), rho, rho_lo, rho_hi,
                     a, auc_lo, auc_hi, 2 * a - 1 if np.isfinite(a) else float("nan"),
                     lift, lift_lo, lift_hi, bool(lift_ok), capture, checks, verdict)


# ------------------------------------------------------------------ diagnostics

def between_group_share(values, groups) -> float:
    """Share of total variance explained by group means (e.g. how much block-group
    variation in the outcome is between tracts rather than within them). Near 1.0
    means a tract-level layer is NOT blurring away most of the signal."""
    values, groups = np.asarray(values, dtype=float), np.asarray(groups)
    grand = values.mean()
    total = ((values - grand) ** 2).sum()
    if total == 0:
        return float("nan")
    between = 0.0
    for g in np.unique(groups):
        v = values[groups == g]
        between += len(v) * (v.mean() - grand) ** 2
    return float(between / total)


def decile_table(score, claims, exposure, paid) -> list[dict]:
    score, claims, exposure, paid = (np.asarray(a, dtype=float) for a in (score, claims, exposure, paid))
    d = _deciles(score)
    rows = []
    for k in range(10):
        m = d == k
        rows.append({"decile": k + 1, "units": int(m.sum()), "claims": int(claims[m].sum()),
                     "rate_per_1k": float(claims[m].sum() / max(exposure[m].sum(), 1e-9) * 1000),
                     "paid_share": float(paid[m].sum() / max(paid.sum(), 1e-9))})
    return rows
