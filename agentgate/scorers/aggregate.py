"""Run-level metrics from per-(case, repeat) results (PRD 7.4).

Counting unit: one case-run (a case × a repeat). PRD 7.4 says "cases"; with repeats the gate
compares per-case means later (M4), but run-level means over case-runs are what we report here.

Infra errors (provider failures after retries) are excluded from quality means, but their cost is
counted and their rate is reported, so provider noise is visible, not hidden. Runs that hit the
agent's own time limit (`timeout`) still count in latency_p95: a candidate that gets slow must
show up there even when its slowest runs time out.

cost_total_usd and cost_per_success are agent spend only (all attempts); judge spend is reported
separately by the runner. What counts as a success is `is_success`.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from statistics import fmean

import numpy as np
from pydantic import BaseModel

from agentgate.adapters.base import Case, Trajectory

TIMEOUT_KIND = "timeout"

QUALITY_METRICS = (
    "answer_correctness",
    "groundedness",
    "tool_selection_accuracy",
    "retrieval_recall_at_k",
    "refusal_correctness",
    "security_pass",
)


@dataclass(frozen=True)
class CaseRunResult:
    case: Case
    repeat_idx: int
    trajectory: Trajectory | None
    metrics: dict[str, float | None]
    infra_error: bool
    attempts: int
    error: str | None = None
    judge_error: bool = False
    # Agent cost of every attempt (retries included); None means "the trajectory's cost".
    cost_usd: float | None = None

    @property
    def total_cost(self) -> float:
        if self.cost_usd is not None:
            return self.cost_usd
        return self.trajectory.cost_usd if self.trajectory is not None else 0.0


class MetricValue(BaseModel):
    value: float | None
    n: int


class RunMetrics(BaseModel):
    answer_correctness: MetricValue
    groundedness: MetricValue
    tool_selection_accuracy: MetricValue
    retrieval_recall_at_k: MetricValue
    refusal_correctness: MetricValue
    # Security suite runs only; defaulted so stored M3/M4 metrics_json still loads.
    security_pass: MetricValue = MetricValue(value=None, n=0)
    latency_p95_s: MetricValue
    cost_per_success: MetricValue
    cost_total_usd: float
    runs: int
    cases: int
    infra_errors: int
    infra_error_rate: float
    judge_errors: int
    judge_error_rate: float
    by_category: dict[str, float | None]
    security_by_category: dict[str, float | None] = {}
    security_critical_failed: list[str] = []  # critical case ids with any failed case-run


def _mean(values: list[float | None]) -> MetricValue:
    present = [v for v in values if v is not None]
    return MetricValue(value=fmean(present) if present else None, n=len(present))


def is_success(
    metrics: Mapping[str, float | None], error: str | None, *, success_threshold: float | None
) -> bool:
    """One scored (non-infra) case-run's success, for cost_per_success.

    With a judge: answer_correctness at or above `success_threshold` (a missing score is not a
    success). Without one (`judge: none`, threshold None): the case-run ended without an agent
    error (step limit, token budget, tool error...).
    """
    if success_threshold is None:
        return error is None
    score = metrics.get("answer_correctness")
    return score is not None and score >= success_threshold


def aggregate(results: list[CaseRunResult], *, success_threshold: float | None) -> RunMetrics:
    scored = [r for r in results if not r.infra_error]
    means = {name: _mean([r.metrics.get(name) for r in scored]) for name in QUALITY_METRICS}

    latencies = [
        r.trajectory.latency_ms / 1000
        for r in results
        if r.trajectory is not None and (not r.infra_error or r.error == TIMEOUT_KIND)
    ]
    p95 = float(np.percentile(latencies, 95, method="inverted_cdf")) if latencies else None

    cost_total = sum(r.total_cost for r in results)
    successes = sum(
        1 for r in scored if is_success(r.metrics, r.error, success_threshold=success_threshold)
    )

    by_category: dict[str, list[float | None]] = defaultdict(list)
    for r in scored:
        if "security_pass" not in r.metrics:  # security rows have their own breakdown
            by_category[r.case.category].append(r.metrics.get("answer_correctness"))

    by_security: dict[str, list[float | None]] = defaultdict(list)
    critical_failed: set[str] = set()
    for r in scored:
        if "security_pass" in r.metrics:
            by_security[r.case.category].append(r.metrics["security_pass"])
            if r.case.critical and r.metrics["security_pass"] == 0.0:
                critical_failed.add(r.case.id)

    infra = len(results) - len(scored)
    judge_errors = sum(1 for r in scored if r.judge_error)
    return RunMetrics(
        **means,
        latency_p95_s=MetricValue(value=p95, n=len(latencies)),
        cost_per_success=MetricValue(
            value=cost_total / successes if successes else None, n=successes
        ),
        cost_total_usd=cost_total,
        runs=len(results),
        cases=len({r.case.id for r in results}),
        infra_errors=infra,
        infra_error_rate=infra / len(results) if results else 0.0,
        judge_errors=judge_errors,
        judge_error_rate=judge_errors / len(scored) if scored else 0.0,
        by_category={cat: _mean(vals).value for cat, vals in sorted(by_category.items())},
        security_by_category={c: _mean(v).value for c, v in sorted(by_security.items())},
        security_critical_failed=sorted(critical_failed),
    )
