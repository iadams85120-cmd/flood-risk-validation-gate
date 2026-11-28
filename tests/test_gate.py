import numpy as np
import pytest

from riskgate import gate

TH = gate.Thresholds()


@pytest.fixture(scope="module")
def world():
    rng = np.random.default_rng(1)
    n = 960
    blocks = np.repeat(np.arange(40), 24)
    hazard = rng.normal(0, 1, 40)[blocks] + rng.normal(0, 0.7, n)
    exposure = rng.integers(200, 1500, n).astype(float)
    claims = rng.poisson(exposure * 0.004 * np.exp(1.2 * hazard)).astype(float)
    paid = claims * rng.lognormal(10, 1, n)
    return rng, hazard, claims, paid, exposure, blocks


def run(world, score, name="x"):
    _, _, claims, paid, exposure, blocks = world
    return gate.evaluate(name, score, claims, paid, exposure, blocks, TH, replicates=300, seed=3)


def test_real_signal_passes(world):
    rng, hazard, *_ = world
    card = run(world, hazard + rng.normal(0, 0.5, len(hazard)))
    assert card.verdict == gate.PASS and all(card.checks.values())


def test_flipped_signal_is_called_inverse(world):
    rng, hazard, *_ = world
    assert run(world, -hazard + rng.normal(0, 0.5, len(hazard))).verdict == gate.INVERSE


def test_noise_has_no_usable_signal(world):
    rng, hazard, *_ = world
    card = run(world, rng.normal(size=len(hazard)))
    assert card.verdict == gate.NO_SIGNAL and not card.checks["spearman_ci_lower"]


def test_bootstrap_is_reproducible(world):
    rng, hazard, *_ = world
    s = hazard + 0.3
    a, b = run(world, s), run(world, s)
    assert (a.spearman_lo, a.lift_hi) == (b.spearman_lo, b.lift_hi)


def test_lift_with_empty_bottom_decile_cannot_pass():
    # Bottom decile has zero claims: the top/bottom ratio is infinite and its CI is meaningless.
    n = 400
    score = np.arange(n, dtype=float)
    claims = np.where(score >= 40, 3.0, 0.0)
    card = gate.evaluate("edge", score, claims, claims * 1e4, np.full(n, 500.0), np.arange(n) // 10,
                         TH, replicates=200, seed=1)
    assert not card.lift_interpretable
    assert not card.checks["top_decile_lift_ci_lower"]


def test_auc_and_spearman_basics():
    assert gate.auc(np.array([1, 2, 3, 4.0]), np.array([False, False, True, True])) == 1.0
    assert gate.spearman(np.arange(10.0), np.arange(10.0) ** 2) == pytest.approx(1.0)


def test_between_group_share():
    groups = np.repeat([0, 1], 50)
    assert gate.between_group_share(np.repeat([1.0, 5.0], 50), groups) == pytest.approx(1.0)
    rng = np.random.default_rng(0)
    assert gate.between_group_share(rng.normal(size=100), groups) < 0.1


def test_units_without_exposure_are_dropped():
    card = gate.evaluate("x", np.arange(30.0), np.ones(30), np.ones(30), np.r_[np.zeros(10), np.ones(20) * 100],
                         np.arange(30) // 3, TH, replicates=50)
    assert card.n_units == 20
