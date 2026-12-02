"""Paired bootstrap over cases (PRD 7.5).

The resampling unit is the case. A case's K repeats are averaged (0-1 metrics) or pooled (latency,
cost) inside the case, and are never treated as independent evidence. Baseline and candidate are
resampled with the SAME case indices (paired), so between-case difficulty cancels out.

One seeded index matrix per comparison is shared by every metric with the same number of cases,
so a comparison is reproducible and its metrics see the same resamples.

The point estimate is always the statistic on the observed data; the interval is the percentile
interval of the bootstrap distribution.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

import numpy as np
import numpy.typing as npt

FloatArray = npt.NDArray[np.float64]
IndexArray = npt.NDArray[np.int64]


class CaseStat(Protocol):
    """A statistic pooled over a multiset of cases (latency p95, cost per success)."""

    def __call__(self, case_idx: IndexArray) -> float | None:
        """The statistic over the chosen cases (with repetition); None when undefined."""
        ...

    def batch(self, idx: IndexArray) -> FloatArray:
        """The statistic for every row of a (resamples, n) index matrix; NaN when undefined."""
        ...


MAX_UNDEFINED = 0.05


@dataclass(frozen=True)
class Interval:
    estimate: float  # statistic on the observed data
    low: float
    high: float
    n: int  # paired cases
    resamples: int  # resamples used (relative statistics can be undefined in some)


def resample_indices(n: int, *, resamples: int, seed: int) -> IndexArray:
    """(resamples, n) matrix of case indices drawn with replacement."""
    if n < 2:
        raise ValueError("need at least 2 paired cases")
    return np.random.default_rng(seed).integers(0, n, size=(resamples, n), dtype=np.int64)


def _bounds(values: FloatArray, confidence: float) -> tuple[float, float]:
    tail = (1 - confidence) / 2 * 100
    low, high = np.percentile(values, [tail, 100 - tail])
    return float(low), float(high)


def _check_idx(idx: IndexArray, n: int) -> None:
    if idx.ndim != 2 or idx.shape[1] != n:
        raise ValueError(f"index matrix must have {n} columns")


def paired_mean_delta(
    base: FloatArray, cand: FloatArray, idx: IndexArray, *, confidence: float
) -> Interval:
    """Mean of d = cand - base over cases (both aligned by case), with a bootstrap CI."""
    if base.shape != cand.shape or base.ndim != 1:
        raise ValueError("baseline and candidate must be 1-d arrays of the same length")
    if not (np.isfinite(base).all() and np.isfinite(cand).all()):
        raise ValueError("values must be finite")
    _check_idx(idx, len(base))
    d = cand - base
    low, high = _bounds(d[idx].mean(axis=1), confidence)
    # A zero-variance d gives a CI of exactly [x, x]; keep it exact despite float rounding.
    if np.ptp(d) == 0:
        low = high = float(d[0])
    return Interval(float(d.mean()), low, high, len(d), idx.shape[0])


def paired_relative_change(
    base_stat: CaseStat,
    cand_stat: CaseStat,
    n: int,
    idx: IndexArray,
    *,
    confidence: float,
    max_undefined: float = MAX_UNDEFINED,
) -> Interval | None:
    """cand/base - 1 of a pooled statistic. None if the observed statistic is undefined, or more
    than `max_undefined` of the resamples are (base statistic None or 0, or candidate None)."""
    _check_idx(idx, n)
    everything = np.arange(n, dtype=np.int64)
    observed = _ratio(base_stat(everything), cand_stat(everything))
    if observed is None:
        return None
    b, c = base_stat.batch(idx), cand_stat.batch(idx)
    with np.errstate(divide="ignore", invalid="ignore"):
        changes = c / b - 1
    changes = changes[np.isfinite(changes)]
    if len(changes) < (1 - max_undefined) * len(idx):
        return None
    low, high = _bounds(changes, confidence)
    return Interval(observed, low, high, n, len(changes))


def mean_interval(values: FloatArray, idx: IndexArray, *, confidence: float) -> Interval:
    """One run's mean over per-case values (one value per case), with a case-bootstrap CI."""
    if values.ndim != 1 or not np.isfinite(values).all():
        raise ValueError("values must be a finite 1-d array")
    _check_idx(idx, len(values))
    low, high = _bounds(values[idx].mean(axis=1), confidence)
    if np.ptp(values) == 0:
        low = high = float(values[0])
    return Interval(float(values.mean()), low, high, len(values), idx.shape[0])


def stat_interval(
    stat: CaseStat,
    n: int,
    idx: IndexArray,
    *,
    confidence: float,
    max_undefined: float = MAX_UNDEFINED,
) -> Interval | None:
    """One run's pooled statistic (p95, cost per success) with a case-bootstrap CI. None when it
    is undefined on the data, or in more than `max_undefined` of the resamples."""
    _check_idx(idx, n)
    observed = stat(np.arange(n, dtype=np.int64))
    if observed is None:
        return None
    values = stat.batch(idx)
    values = values[np.isfinite(values)]
    if len(values) < (1 - max_undefined) * len(idx):
        return None
    low, high = _bounds(values, confidence)
    return Interval(observed, low, high, n, len(values))


def _ratio(base: float | None, cand: float | None) -> float | None:
    if base is None or cand is None or base == 0:
        return None
    return cand / base - 1


def _counts(idx: IndexArray, n: int) -> FloatArray:
    """(resamples, n): how often each case was drawn in each resample."""
    counts = np.zeros((idx.shape[0], n), dtype=np.float64)
    np.add.at(counts, (np.arange(idx.shape[0])[:, None], idx), 1.0)
    return counts


class _PooledP95:
    """p95 with numpy's `inverted_cdf` (as aggregate.py): the smallest value whose empirical CDF
    reaches 0.95. Batched: weight each sorted value by how often its case was drawn."""

    def __init__(self, groups: Sequence[FloatArray]) -> None:
        self._groups = [np.asarray(g, dtype=np.float64) for g in groups]
        values = np.concatenate(self._groups) if self._groups else np.array([])
        owners = np.repeat(np.arange(len(self._groups)), [len(g) for g in self._groups])
        order = np.argsort(values, kind="stable")
        self._sorted = values[order]
        self._owners = owners[order]

    def __call__(self, case_idx: IndexArray) -> float | None:
        if len(case_idx) == 0:
            return None
        values = np.concatenate([self._groups[i] for i in case_idx])
        if values.size == 0:
            return None
        return float(np.percentile(values, 95, method="inverted_cdf"))

    def batch(self, idx: IndexArray) -> FloatArray:
        out = np.full(idx.shape[0], np.nan)
        if self._sorted.size == 0:
            return out
        weights = _counts(idx, len(self._groups))[:, self._owners]  # (resamples, values)
        cum = np.cumsum(weights, axis=1)
        total = cum[:, -1]
        # Integer weights: compare exactly, without float rounding of 0.95 * total.
        reached = cum * 100 >= total[:, None] * 95
        pos = np.argmax(reached, axis=1)
        ok = total > 0
        out[ok] = self._sorted[pos[ok]]
        return out


class _PooledCostPerSuccess:
    def __init__(self, costs: Sequence[FloatArray], successes: Sequence[FloatArray]) -> None:
        self._cost = np.array([float(np.sum(c)) for c in costs], dtype=np.float64)
        self._wins = np.array([float(np.sum(s)) for s in successes], dtype=np.float64)

    def __call__(self, case_idx: IndexArray) -> float | None:
        wins = float(self._wins[case_idx].sum())
        if wins == 0:
            return None
        return float(self._cost[case_idx].sum()) / wins

    def batch(self, idx: IndexArray) -> FloatArray:
        counts = _counts(idx, len(self._cost))
        wins = counts @ self._wins
        with np.errstate(divide="ignore", invalid="ignore"):
            return np.where(wins > 0, (counts @ self._cost) / wins, np.nan)


def pooled_p95(groups: Sequence[FloatArray]) -> CaseStat:
    """stat(cases) = p95 (inverted_cdf, as in aggregate.py) over the chosen cases' values."""
    return _PooledP95(groups)


def pooled_cost_per_success(
    costs: Sequence[FloatArray], successes: Sequence[FloatArray]
) -> CaseStat:
    """stat(cases) = total cost / number of successes over the chosen cases; None without one."""
    return _PooledCostPerSuccess(costs, successes)
