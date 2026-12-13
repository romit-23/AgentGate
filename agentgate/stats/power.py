"""Statistical power of the gate's 0-1 metric rule, and the minimum detectable regression (MDE).

The rule (agentgate/gate/policy.py over agentgate/gate/compare.py): a 0-1 metric BLOCKS when the
mean paired delta d = candidate - baseline (case means over K repeats) is below -t (t is the
metric's `max_regression`) AND the upper bound of the paired-bootstrap CI is below 0.
Power(E) = P(block | the candidate's true score is E lower on every case).
MDE(p) = the smallest drop E with Power(E) >= p (p = 0.8 by default).

Two ways to compute it:

1. Simulation (`simulate_power`), exactly the gate's rule. Per draw, N cases are picked at random
   from the observed cases (with replacement); each side draws K values from the case's pool of
   observed per-case-run scores (repeats pooled across runs of ONE agent version, with
   replacement), so a case's null delta is mean(K draws) - mean(K draws). The draw's deltas go
   through `bootstrap.paired_mean_delta` with the gate's own seeded index matrix. A true drop E
   shifts every delta by -E, which shifts the point estimate and the CI by exactly -E, so each
   draw has one critical drop e* = max(estimate + t + EPS, ci_high): it blocks iff E > e*.
   One pass over the draws gives the whole power curve (`PowerSimulation.power`), and the MDE
   is a quantile of e* (`PowerSimulation.mde`), monotone by construction.

2. Normal approximation (closed form, microseconds; the fast path for the PR comment):
   the estimate is ~ Normal(-E, se^2) and the CI's upper bound ~ estimate + z * se, so
       Power(E) = Phi((E - max(t, z * se)) / se),   MDE(p) = max(t, z * se) + Phi^-1(p) * se,
   with z = Phi^-1((1 + confidence) / 2). `se` can come from:
   - a gate report: `se_from_interval(ci_low, ci_high)` (the comparison's own CI, same N and K);
   - per-case paired deltas: `se_from_deltas(d)` = sd(d) / sqrt(N);
   - per-case pools at other N and K: `se_from_pools(pools, cases=N, repeats=K)`.

For A3 (one line per metric in the PR comment), from a report's `MetricComparison` `c`:
    mde_from_interval(c.ci_low, c.ci_high, threshold=rule.max_regression,
                      confidence=report.stats.confidence)
   "this run could detect a drop of >= X at 80% power". The two agree within a few thousandths
   on the bundled runs (tests/unit/test_power.py checks it on synthetic pools).

Assumptions (state them with the numbers): the drop is the same on every case (a drop on a few
cases adds variance, so real power is lower); new cases resemble the observed ones; repeats of
a case are exchangeable across runs (no day-to-day drift of the metric); the variance comes from
the runs it was measured on (one agent, one judge).

Pure functions: numpy only, no I/O.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import NormalDist

import numpy as np
import numpy.typing as npt

from agentgate.stats.bootstrap import IndexArray, paired_mean_delta, resample_indices

FloatArray = npt.NDArray[np.float64]

EPS = 1e-12  # policy.EPS: a delta exactly at the threshold passes
DEFAULT_POWER = 0.8
DEFAULT_CONFIDENCE = 0.95
_N = NormalDist()
_NULL_STREAM = 0x504F57  # "POW"


# --- normal approximation ---------------------------------------------------------------------


def _z(confidence: float) -> float:
    if not 0 < confidence < 1:
        raise ValueError("confidence must be in (0, 1)")
    return _N.inv_cdf((1 + confidence) / 2)


def _check_target(power: float) -> None:
    if not 0 < power < 1:
        raise ValueError("power must be in (0, 1)")


def _check_se(se: float, threshold: float) -> None:
    if se < 0 or not math.isfinite(se):
        raise ValueError("se must be finite and >= 0")
    if threshold < 0:
        raise ValueError("threshold must be >= 0")


def normal_power(
    effect: float, *, se: float, threshold: float, confidence: float = DEFAULT_CONFIDENCE
) -> float:
    """P(block) for a true drop `effect` (> 0 is worse), the estimate's standard error `se` and
    the metric's threshold t (`max_regression`)."""
    _check_se(se, threshold)
    if se == 0:
        return 1.0 if effect > threshold + EPS else 0.0
    bar = max(threshold, _z(confidence) * se)
    return _N.cdf((effect - bar) / se)


def normal_mde(
    *,
    se: float,
    threshold: float,
    power: float = DEFAULT_POWER,
    confidence: float = DEFAULT_CONFIDENCE,
) -> float:
    """The smallest drop blocked with probability `power`: max(t, z * se) + Phi^-1(power) * se."""
    _check_se(se, threshold)
    _check_target(power)
    return max(threshold, _z(confidence) * se) + _N.inv_cdf(power) * se


def se_from_interval(low: float, high: float, confidence: float = DEFAULT_CONFIDENCE) -> float:
    """The standard error a (roughly symmetric) CI implies: (high - low) / (2 z)."""
    if high < low:
        raise ValueError("high must be >= low")
    return (high - low) / (2 * _z(confidence))


def se_from_deltas(deltas: FloatArray) -> float:
    """Standard error of the mean paired delta from per-case deltas: sd(d, ddof=1) / sqrt(N)."""
    d = np.asarray(deltas, dtype=np.float64)
    if d.ndim != 1 or len(d) < 2 or not np.isfinite(d).all():
        raise ValueError("need a finite 1-d array of at least 2 deltas")
    return float(np.std(d, ddof=1) / math.sqrt(len(d)))


def se_from_pools(pools: Sequence[FloatArray], *, cases: int, repeats: int) -> float:
    """Standard error of the mean null delta the simulation draws: sqrt(2 E[var_c] / (K N)), with
    var_c the population variance of case c's pool (the cases are picked uniformly)."""
    _check_pools(pools)
    if cases < 1 or repeats < 1:
        raise ValueError("cases and repeats must be >= 1")
    within = float(np.mean([np.var(np.asarray(p, dtype=np.float64)) for p in pools]))
    return math.sqrt(2 * within / repeats / cases)


def mde_from_interval(
    low: float,
    high: float,
    *,
    threshold: float,
    power: float = DEFAULT_POWER,
    confidence: float = DEFAULT_CONFIDENCE,
) -> float:
    """MDE of a comparison from its own CI (a gate report's `ci_low`/`ci_high`)."""
    se = se_from_interval(low, high, confidence)
    return normal_mde(se=se, threshold=threshold, power=power, confidence=confidence)


# --- simulation -------------------------------------------------------------------------------


def _check_pools(pools: Sequence[FloatArray]) -> None:
    if not pools:
        raise ValueError("need at least one case pool")
    for p in pools:
        a = np.asarray(p, dtype=np.float64)
        if a.ndim != 1 or a.size == 0 or not np.isfinite(a).all():
            raise ValueError("every pool must be a non-empty finite 1-d array")


def simulate_null_deltas(
    pools: Sequence[FloatArray], *, cases: int, repeats: int, draws: int, seed: int
) -> FloatArray:
    """(draws, cases) per-case paired deltas with no true difference (the A/A distribution)."""
    _check_pools(pools)
    if cases < 1 or repeats < 1 or draws < 1:
        raise ValueError("cases, repeats and draws must be >= 1")
    # Its own stream: the bootstrap's index matrix is drawn from `seed` itself.
    rng = np.random.default_rng([seed, _NULL_STREAM])
    arrays = [np.asarray(p, dtype=np.float64) for p in pools]
    flat = np.concatenate(arrays)
    sizes = np.array([len(a) for a in arrays], dtype=np.int64)
    starts = np.concatenate([[0], np.cumsum(sizes)[:-1]]).astype(np.int64)
    chosen = rng.integers(0, len(arrays), size=(draws, cases))

    def side() -> FloatArray:
        pos = (rng.random((draws, cases, repeats)) * sizes[chosen][..., None]).astype(np.int64)
        values: FloatArray = flat[starts[chosen][..., None] + pos]
        return values.mean(axis=2)

    base = side()
    return side() - base


def critical_drops(
    null_deltas: FloatArray, *, threshold: float, idx: IndexArray, confidence: float
) -> FloatArray:
    """Per draw, e* = max(estimate + t + EPS, ci_high): the draw blocks a true drop E iff E > e*.
    Uses the gate's paired bootstrap (`paired_mean_delta`) with the given index matrix."""
    if threshold < 0:
        raise ValueError("threshold must be >= 0")
    n = null_deltas.shape[1]
    zeros = np.zeros(n, dtype=np.float64)
    out = np.empty(null_deltas.shape[0], dtype=np.float64)
    for i, row in enumerate(null_deltas):
        iv = paired_mean_delta(zeros, row, idx, confidence=confidence)
        out[i] = max(iv.estimate + threshold + EPS, iv.high)
    return out


@dataclass(frozen=True)
class PowerSimulation:
    critical: FloatArray  # sorted critical drops, one per draw
    cases: int
    repeats: int
    threshold: float
    draws: int
    resamples: int
    confidence: float
    seed: int

    def power(self, effect: float) -> float:
        """Share of draws that block a true drop `effect`."""
        return float(np.count_nonzero(self.critical < effect)) / self.draws

    def mde(self, power: float = DEFAULT_POWER) -> float:
        """The smallest drop with at least `power` (the infimum: any larger drop reaches it)."""
        _check_target(power)
        k = math.ceil(power * self.draws - 1e-9)
        return float(self.critical[max(k, 1) - 1])

    def monte_carlo_error(self, effect: float) -> float:
        """Standard error of `power(effect)` from the finite number of draws."""
        p = self.power(effect)
        return math.sqrt(p * (1 - p) / self.draws)


def simulate_power(
    pools: Sequence[FloatArray],
    *,
    cases: int,
    repeats: int,
    threshold: float,
    draws: int = 1000,
    resamples: int = 2000,
    seed: int = 20261127,
    confidence: float = DEFAULT_CONFIDENCE,
) -> PowerSimulation:
    """Simulate the gate on `cases` cases x `repeats` repeats per side, `draws` times.

    The bootstrap index matrix is the gate's: `resample_indices(cases, resamples, seed)`
    (with the config's seed and resamples it is the very matrix the gate would use)."""
    if cases < 2:
        raise ValueError("need at least 2 cases")
    if threshold < 0:
        raise ValueError("threshold must be >= 0")
    nulls = simulate_null_deltas(pools, cases=cases, repeats=repeats, draws=draws, seed=seed)
    idx = resample_indices(cases, resamples=resamples, seed=seed)
    critical = np.sort(critical_drops(nulls, threshold=threshold, idx=idx, confidence=confidence))
    return PowerSimulation(
        critical=critical,
        cases=cases,
        repeats=repeats,
        threshold=threshold,
        draws=draws,
        resamples=resamples,
        confidence=confidence,
        seed=seed,
    )
