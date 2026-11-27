"""Paired bootstrap on SYNTHETIC arrays: known regression, no regression, noisy-but-equal."""

from __future__ import annotations

import time

import numpy as np
import numpy.typing as npt
import pytest

from agentgate.stats.bootstrap import (
    Interval,
    paired_mean_delta,
    paired_relative_change,
    pooled_cost_per_success,
    pooled_p95,
    resample_indices,
)

N = 50
B = 10_000
SEED = 20261127

FloatArray = npt.NDArray[np.float64]


def _base(seed: int = 0) -> FloatArray:
    return np.random.default_rng(seed).uniform(0.7, 1.0, N)


def test_known_regression_is_detected() -> None:
    rng = np.random.default_rng(1)
    base = _base()
    cand = base - 0.10 + rng.normal(0, 0.03, N)
    idx = resample_indices(N, resamples=B, seed=SEED)
    iv = paired_mean_delta(base, cand, idx, confidence=0.95)
    assert iv.estimate == pytest.approx(float((cand - base).mean()))
    assert iv.estimate == pytest.approx(-0.10, abs=0.02)
    assert iv.low < iv.estimate < iv.high < 0
    assert iv.n == N
    assert iv.resamples == B


def test_no_regression_gives_a_zero_width_interval() -> None:
    base = _base()
    idx = resample_indices(N, resamples=B, seed=SEED)
    iv = paired_mean_delta(base, base.copy(), idx, confidence=0.95)
    assert (iv.estimate, iv.low, iv.high) == (0.0, 0.0, 0.0)


def _noisy_pair(seed: int) -> tuple[FloatArray, FloatArray]:
    rng = np.random.default_rng(seed)
    truth = rng.uniform(0.5, 1.0, N)  # per-case difficulty, shared by both versions
    base = np.clip(truth + rng.normal(0, 0.15, N), 0, 1)
    cand = np.clip(truth + rng.normal(0, 0.15, N), 0, 1)
    return base, cand


def test_noisy_but_equal_contains_zero() -> None:
    base, cand = _noisy_pair(7)
    iv = paired_mean_delta(base, cand, resample_indices(N, resamples=B, seed=SEED), confidence=0.95)
    assert iv.low < 0 < iv.high


def test_noisy_but_equal_coverage_over_many_seeds() -> None:
    idx = resample_indices(N, resamples=2_000, seed=SEED)
    covered = 0
    for seed in range(200):
        base, cand = _noisy_pair(1_000 + seed)
        iv = paired_mean_delta(base, cand, idx, confidence=0.95)
        covered += iv.low <= 0 <= iv.high
    assert covered / 200 >= 0.88


def test_same_seed_is_deterministic_and_seed_matters() -> None:
    base, cand = _noisy_pair(3)
    a = paired_mean_delta(base, cand, resample_indices(N, resamples=B, seed=1), confidence=0.95)
    b = paired_mean_delta(base, cand, resample_indices(N, resamples=B, seed=1), confidence=0.95)
    c = paired_mean_delta(base, cand, resample_indices(N, resamples=B, seed=2), confidence=0.95)
    assert a == b
    assert (a.low, a.high) != (c.low, c.high)
    assert a.estimate == c.estimate


def test_confidence_widens_the_interval() -> None:
    base, cand = _noisy_pair(4)
    idx = resample_indices(N, resamples=B, seed=SEED)
    narrow = paired_mean_delta(base, cand, idx, confidence=0.80)
    wide = paired_mean_delta(base, cand, idx, confidence=0.99)
    assert wide.low < narrow.low and wide.high > narrow.high


def _latencies(seed: int, scale: float = 1.0) -> list[FloatArray]:
    rng = np.random.default_rng(seed)
    return [rng.lognormal(1.5, 0.4, 3) * scale for _ in range(N)]


def test_relative_p95_detects_a_slowdown() -> None:
    base = _latencies(5)
    cand = [g * 1.5 for g in base]
    idx = resample_indices(N, resamples=B, seed=SEED)
    iv = paired_relative_change(pooled_p95(base), pooled_p95(cand), N, idx, confidence=0.95)
    assert iv is not None
    assert iv.estimate == pytest.approx(0.5)
    assert iv.low > 0


def test_relative_p95_identical_contains_zero() -> None:
    base = _latencies(5)
    idx = resample_indices(N, resamples=B, seed=SEED)
    iv = paired_relative_change(pooled_p95(base), pooled_p95(base), N, idx, confidence=0.95)
    assert iv is not None
    assert iv.estimate == 0.0
    assert iv.low <= 0 <= iv.high


def test_relative_p95_noisy_equal_contains_zero() -> None:
    idx = resample_indices(N, resamples=B, seed=SEED)
    iv = paired_relative_change(
        pooled_p95(_latencies(5)), pooled_p95(_latencies(6)), N, idx, confidence=0.95
    )
    assert iv is not None
    assert iv.low < 0 < iv.high


def test_pooled_p95_uses_inverted_cdf_over_chosen_cases() -> None:
    groups = [np.array([1.0, 2.0]), np.array([10.0]), np.array([])]
    stat = pooled_p95(groups)
    assert stat(np.array([0, 1])) == 10.0
    assert stat(np.array([0, 0])) == 2.0  # resampling with repetition
    assert stat(np.array([2])) is None  # no values


def _cost_groups(success_rate: float, seed: int) -> tuple[list[FloatArray], list[FloatArray]]:
    rng = np.random.default_rng(seed)
    costs = [rng.uniform(0.001, 0.004, 3) for _ in range(N)]
    succ = [(rng.uniform(0, 1, 3) < success_rate).astype(np.float64) for _ in range(N)]
    return costs, succ


def test_cost_per_success() -> None:
    costs = [np.array([1.0, 1.0]), np.array([2.0])]
    succ = [np.array([1.0, 0.0]), np.array([1.0])]
    stat = pooled_cost_per_success(costs, succ)
    assert stat(np.array([0, 1])) == pytest.approx(4.0 / 2)
    assert stat(np.array([0, 0])) == pytest.approx(4.0 / 2)


def test_cost_per_success_without_successes_is_undefined() -> None:
    costs, _ = _cost_groups(0.9, 8)
    zero = [np.zeros(3) for _ in range(N)]
    idx = resample_indices(N, resamples=2_000, seed=SEED)
    base = pooled_cost_per_success(costs, zero)
    cand = pooled_cost_per_success(costs, [np.ones(3) for _ in range(N)])
    assert base(np.arange(N)) is None
    assert paired_relative_change(base, cand, N, idx, confidence=0.95) is None


def test_rare_undefined_resamples_are_dropped() -> None:
    # Only one case has a success: a resample misses it with probability (49/50)^50 ≈ 36%.
    costs = [np.array([1.0]) for _ in range(N)]
    succ = [np.array([1.0 if i == 0 else 0.0]) for i in range(N)]
    stat = pooled_cost_per_success(costs, succ)
    idx = resample_indices(N, resamples=2_000, seed=SEED)
    assert paired_relative_change(stat, stat, N, idx, confidence=0.95) is None  # > 5% undefined
    # Plenty of successes: no undefined resamples, all of them used.
    costs2, succ2 = _cost_groups(0.9, 9)
    s2 = pooled_cost_per_success(costs2, succ2)
    iv = paired_relative_change(s2, s2, N, idx, confidence=0.95)
    assert isinstance(iv, Interval)
    assert iv.resamples == 2_000


def test_some_undefined_resamples_within_tolerance() -> None:
    costs = [np.array([1.0]) for _ in range(N)]
    # 4 cases with a success: P(miss all) = (46/50)^50 ≈ 1.5% of resamples.
    succ = [np.array([1.0 if i < 4 else 0.0]) for i in range(N)]
    stat = pooled_cost_per_success(costs, succ)
    idx = resample_indices(N, resamples=4_000, seed=SEED)
    iv = paired_relative_change(stat, stat, N, idx, confidence=0.95)
    assert iv is not None
    assert 0 < 4_000 - iv.resamples < 200


@pytest.mark.parametrize(
    ("base", "cand", "message"),
    [
        (np.ones(5), np.ones(4), "same length"),
        (np.array([np.nan, 1.0, 1.0]), np.ones(3), "finite"),
        (np.ones(3), np.array([1.0, np.inf, 1.0]), "finite"),
    ],
)
def test_paired_mean_delta_rejects_bad_input(
    base: FloatArray, cand: FloatArray, message: str
) -> None:
    idx = resample_indices(len(base), resamples=1_000, seed=SEED)
    with pytest.raises(ValueError, match=message):
        paired_mean_delta(base, cand, idx, confidence=0.95)


def test_index_matrix_must_match_n() -> None:
    idx = resample_indices(4, resamples=1_000, seed=SEED)
    with pytest.raises(ValueError, match="index matrix"):
        paired_mean_delta(np.ones(5), np.ones(5), idx, confidence=0.95)
    stat = pooled_p95([np.ones(1)] * 5)
    with pytest.raises(ValueError, match="index matrix"):
        paired_relative_change(stat, stat, 5, idx, confidence=0.95)


def test_too_few_cases() -> None:
    with pytest.raises(ValueError, match="at least 2"):
        resample_indices(1, resamples=1_000, seed=SEED)


def test_relative_change_undefined_when_observed_is_undefined() -> None:
    idx = resample_indices(3, resamples=1_000, seed=SEED)
    empty = pooled_p95([np.array([]), np.array([]), np.array([])])
    full = pooled_p95([np.ones(1)] * 3)
    assert paired_relative_change(empty, full, 3, idx, confidence=0.95) is None
    assert paired_relative_change(full, empty, 3, idx, confidence=0.95) is None


def test_runtime_of_a_full_comparison() -> None:
    base, cand = _latencies(1), _latencies(2)
    start = time.perf_counter()
    idx = resample_indices(N, resamples=B, seed=SEED)
    paired_relative_change(pooled_p95(base), pooled_p95(cand), N, idx, confidence=0.95)
    paired_mean_delta(_base(), _base(1), idx, confidence=0.95)
    assert time.perf_counter() - start < 3.0


@pytest.mark.parametrize("sizes", [[3] * 50, [1, 2, 3, 0, 5] * 10])
def test_batched_p95_matches_numpy_per_resample(sizes: list[int]) -> None:
    rng = np.random.default_rng(11)
    # Rounded values force ties, the hard case for an inverted-CDF quantile.
    groups = [np.round(rng.lognormal(1.5, 0.4, k), 1) for k in sizes]
    stat = pooled_p95(groups)
    idx = resample_indices(len(groups), resamples=300, seed=3)
    batch = stat.batch(idx)
    for row, got in zip(idx, batch, strict=True):
        want = stat(row)
        assert (want is None and np.isnan(got)) or got == want


def test_batched_cost_per_success_matches_scalar() -> None:
    costs, succ = _cost_groups(0.3, 12)
    stat = pooled_cost_per_success(costs, succ)
    idx = resample_indices(N, resamples=300, seed=4)
    for row, got in zip(idx, stat.batch(idx), strict=True):
        want = stat(row)
        assert (want is None and np.isnan(got)) or got == pytest.approx(want)
