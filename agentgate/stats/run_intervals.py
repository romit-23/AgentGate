"""One run's metrics with case-bootstrap confidence intervals, for the dashboard's run page.

Same resampling unit as the gate (stats/bootstrap.py): the case. A case's repeats are averaged
(0-1 metrics) or pooled (latency, cost) inside the case. The estimate is therefore the mean of
per-case means, which can differ slightly from the stored run metric (a mean over case-runs)
when cases have different numbers of scored repeats.
"""

from __future__ import annotations

import numpy as np
from pydantic import BaseModel

from agentgate.config import StatsSection
from agentgate.gate.data import RunData
from agentgate.stats.bootstrap import (
    CaseStat,
    FloatArray,
    mean_interval,
    pooled_cost_per_success,
    pooled_p95,
    resample_indices,
    stat_interval,
)

# 0-1 metrics, as named in case_results.metrics_json, in display order.
MEAN_METRICS = (
    "answer_correctness",
    "groundedness",
    "tool_selection_accuracy",
    "retrieval_recall_at_k",
    "refusal_correctness",
    "security_pass",
)


class MetricInterval(BaseModel):
    metric: str
    value: float | None
    low: float | None = None  # None: no interval (fewer than 2 cases, or undefined)
    high: float | None = None
    n_cases: int
    kind: str = "mean"  # mean | p95 | ratio


def _arrays(groups: dict[str, list[float]], cases: list[str]) -> list[FloatArray]:
    return [np.asarray(groups.get(c, []), dtype=np.float64) for c in cases]


def run_intervals(
    data: RunData, *, success_threshold: float, stats: StatsSection
) -> list[MetricInterval]:
    """Every metric the run has values for, in a fixed order."""
    out: list[MetricInterval] = []
    for metric in MEAN_METRICS:
        means = data.case_means(metric)
        if not means:
            continue
        values = np.asarray([means[c] for c in sorted(means)], dtype=np.float64)
        if len(values) < 2:
            out.append(MetricInterval(metric=metric, value=float(values[0]), n_cases=1))
            continue
        idx = resample_indices(len(values), resamples=stats.resamples, seed=stats.seed)
        iv = mean_interval(values, idx, confidence=stats.confidence)
        out.append(
            MetricInterval(metric=metric, value=iv.estimate, low=iv.low, high=iv.high, n_cases=iv.n)
        )

    latencies = data.latencies()
    if latencies:
        cases = sorted(latencies)
        p95 = pooled_p95(_arrays(latencies, cases))
        out.append(_pooled("latency_p95_s", "p95", p95, len(cases), stats))
    if data.case_values("answer_correctness"):
        costs, wins = data.costs(), data.successes(success_threshold)
        cases = sorted(costs)
        cps = pooled_cost_per_success(_arrays(costs, cases), _arrays(wins, cases))
        out.append(_pooled("cost_per_success", "ratio", cps, len(cases), stats))
    return out


def _pooled(metric: str, kind: str, stat: CaseStat, n: int, stats: StatsSection) -> MetricInterval:
    observed = stat(np.arange(n, dtype=np.int64))
    iv = None
    if n >= 2 and observed is not None:
        idx = resample_indices(n, resamples=stats.resamples, seed=stats.seed)
        iv = stat_interval(stat, n, idx, confidence=stats.confidence)
    if iv is None:
        return MetricInterval(metric=metric, value=observed, n_cases=n, kind=kind)
    return MetricInterval(
        metric=metric, value=iv.estimate, low=iv.low, high=iv.high, n_cases=n, kind=kind
    )
