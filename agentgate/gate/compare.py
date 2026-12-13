"""Compare two stored runs case by case: one paired estimate + 95% CI per gated metric.

- 0-1 metrics (`kind="absolute"`): each case's mean over its repeats; the paired cases are those
  measured on both sides. Baseline/candidate are the means over the paired cases only, so the Δ
  column is exactly candidate − baseline.
- latency_p95 and cost_per_success (`kind="relative"`): a pooled statistic over the paired cases'
  case-runs, compared as candidate/baseline − 1. latency_p95 here covers the paired cases only,
  so it can differ slightly from the run's own `latency_p95_s` when a case is missing on one side.
- Fewer than `policy.min_paired_cases` paired cases: no CI, and the policy skips the metric.
- security_pass_rate is an absolute metric over the two SECURITY runs (a separate dataset);
  without them it is reported as not run, and the policy skips it.
- Minimum detectable regression (`mde`, 0-1 metrics with `max_regression` and a CI, not
  security_pass_rate): the smallest true drop this comparison would flag with 80% power, by the
  normal approximation from its own CI (agentgate/stats/power.py). It is left out of plain
  dumps (the stored decision, the website upload keep their format); `render_json` includes it
  through `POWER_CONTEXT`.

This module computes; it never decides. Thresholds and hard rules live in policy.py.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any, Literal

import numpy as np
from pydantic import (
    BaseModel,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    model_serializer,
)

from agentgate.config import (
    RELATIVE_METRICS,
    GateConfig,
    GateRule,
    metric_key,
    success_threshold,
)
from agentgate.gate.data import RunData
from agentgate.stats.bootstrap import (
    IndexArray,
    Interval,
    paired_mean_delta,
    paired_relative_change,
    pooled_cost_per_success,
    pooled_p95,
    resample_indices,
)
from agentgate.stats.power import mde_from_interval

Kind = Literal["absolute", "relative"]
_IndexFn = Callable[[int], IndexArray]  # n paired cases -> the shared (resamples, n) matrix
SECURITY_METRIC = "security_pass_rate"
# Serialization context that keeps the power fields (`mde`, `warn_only`) in a dump.
POWER_CONTEXT: dict[str, bool] = {"power": True}
_POWER_FIELDS = ("mde", "warn_only")


class MetricComparison(BaseModel):
    metric: str  # config name, e.g. "retrieval_recall_at_5", "latency_p95"
    kind: Kind
    baseline: float | None
    candidate: float | None
    delta: float | None  # absolute Δ, or relative change (0.25 = +25%)
    ci_low: float | None = None
    ci_high: float | None = None
    n_cases: int
    note: str | None = None
    # The smallest true drop flagged with 80% power (normal approximation from the CI; optimistic
    # below ~20 cases x 1 repeat). None: not a 0-1 `max_regression` metric, no CI, or a report
    # stored before v0.3.
    mde: float | None = None
    warn_only: bool = False  # the rule only warns (ADR 0009): the MDE line says "warn"

    @model_serializer(mode="wrap")
    def _power_only_on_request(
        self, handler: SerializerFunctionWrapHandler, info: SerializationInfo
    ) -> Any:
        data = handler(self)
        context = info.context if isinstance(info.context, dict) else {}
        if isinstance(data, dict) and not context.get("power"):
            for name in _POWER_FIELDS:
                data.pop(name, None)
        return data


class FlippedCase(BaseModel):
    case_id: str
    baseline_mean: float
    candidate_mean: float
    trace_ids: list[str]  # the candidate's traces of this case


class Rates(BaseModel):
    runs: int
    infra_error_rate: float
    judge_error_rate: float
    agent_failure_rate: float


class Comparison(BaseModel):
    metrics: list[MetricComparison]
    flipped: list[FlippedCase]
    baseline_rates: Rates
    candidate_rates: Rates
    security_rates: tuple[Rates, Rates] | None = None  # (baseline, candidate) security runs
    seed: int
    resamples: int
    confidence: float
    # Hours between the two golden runs' finish times (None: a time is missing). Latency and
    # cost drift between days, so their rules can require runs measured close together.
    hours_apart: float | None = None


def hours_apart(base: RunData, cand: RunData) -> float | None:
    """Absolute hours between the runs' `finished_at` (ISO 8601); None if either is missing."""
    if base.run.finished_at is None or cand.run.finished_at is None:
        return None
    try:
        a = datetime.fromisoformat(base.run.finished_at)
        b = datetime.fromisoformat(cand.run.finished_at)
        return abs((b - a).total_seconds()) / 3600
    except (TypeError, ValueError):  # unparseable, or naive vs aware
        return None


def compare_runs(
    base: RunData,
    cand: RunData,
    cfg: GateConfig,
    *,
    security: tuple[RunData, RunData] | None = None,
) -> Comparison:
    indices: dict[int, IndexArray] = {}

    def idx(n: int) -> IndexArray:
        if n not in indices:
            indices[n] = resample_indices(n, resamples=cfg.stats.resamples, seed=cfg.stats.seed)
        return indices[n]

    metrics: list[MetricComparison] = []
    for name, rule in cfg.gates.items():
        if name == SECURITY_METRIC:
            if security is not None:
                metrics.append(_absolute(name, rule, security[0], security[1], cfg, idx))
            else:
                metrics.append(
                    MetricComparison(
                        metric=name,
                        kind="absolute",
                        baseline=None,
                        candidate=None,
                        delta=None,
                        n_cases=0,
                        note="security suite not run",
                    )
                )
        elif name in RELATIVE_METRICS:
            metrics.append(_relative(name, base, cand, cfg, idx))
        else:
            metrics.append(_absolute(name, rule, base, cand, cfg, idx))
    return Comparison(
        metrics=metrics,
        flipped=_flipped(base, cand, cfg.scoring.success_threshold),
        baseline_rates=_rates(base, cfg),
        candidate_rates=_rates(cand, cfg),
        security_rates=(
            (_rates(security[0], cfg), _rates(security[1], cfg)) if security is not None else None
        ),
        seed=cfg.stats.seed,
        resamples=cfg.stats.resamples,
        confidence=cfg.stats.confidence,
        hours_apart=hours_apart(base, cand),
    )


def _too_few(n: int, cfg: GateConfig) -> str | None:
    minimum = cfg.policy.min_paired_cases
    return f"only {n} paired cases (< {minimum})" if n < minimum else None


def _absolute(
    name: str, rule: GateRule, base: RunData, cand: RunData, cfg: GateConfig, idx: _IndexFn
) -> MetricComparison:
    key = metric_key(name)
    b, c = base.case_means(key), cand.case_means(key)
    ids = sorted(set(b) & set(c))
    if not ids:
        return MetricComparison(
            metric=name,
            kind="absolute",
            baseline=None,
            candidate=None,
            delta=None,
            n_cases=0,
            note="no paired cases",
        )
    bv = np.array([b[i] for i in ids], dtype=np.float64)
    cv = np.array([c[i] for i in ids], dtype=np.float64)
    note = _too_few(len(ids), cfg)
    iv: Interval | None = None
    if note is None:
        iv = paired_mean_delta(bv, cv, idx(len(ids)), confidence=cfg.stats.confidence)
    mde: float | None = None
    if iv is not None and rule.max_regression is not None and name != SECURITY_METRIC:
        mde = mde_from_interval(
            iv.low, iv.high, threshold=rule.max_regression, confidence=cfg.stats.confidence
        )
    return MetricComparison(
        metric=name,
        kind="absolute",
        baseline=float(bv.mean()),
        candidate=float(cv.mean()),
        delta=float(cv.mean() - bv.mean()),
        ci_low=iv.low if iv else None,
        ci_high=iv.high if iv else None,
        n_cases=len(ids),
        note=note,
        mde=mde,
        warn_only=rule.warn_only,
    )


def _relative(
    name: str, base: RunData, cand: RunData, cfg: GateConfig, idx: _IndexFn
) -> MetricComparison:
    threshold = success_threshold(cfg)
    if name == "latency_p95":
        b_lat, c_lat = base.latencies(), cand.latencies()
        ids = sorted(set(b_lat) & set(c_lat))
        b_stat = pooled_p95([np.array(b_lat[i]) for i in ids])
        c_stat = pooled_p95([np.array(c_lat[i]) for i in ids])
    else:  # cost_per_success
        b_cost, c_cost = base.costs(), cand.costs()
        b_win, c_win = base.successes(threshold), cand.successes(threshold)
        ids = sorted(set(b_cost) & set(c_cost))
        b_stat = pooled_cost_per_success(
            [np.array(b_cost[i]) for i in ids], [np.array(b_win.get(i, [])) for i in ids]
        )
        c_stat = pooled_cost_per_success(
            [np.array(c_cost[i]) for i in ids], [np.array(c_win.get(i, [])) for i in ids]
        )
    n = len(ids)
    every = np.arange(n, dtype=np.int64)
    b_val = b_stat(every) if n else None
    c_val = c_stat(every) if n else None
    note = _too_few(n, cfg)
    if b_val is None or c_val is None or b_val == 0:
        side = "baseline" if b_val is None or b_val == 0 else "candidate"
        if b_val == 0:
            # A relative change from 0 is undefined (e.g. an agent that reports no cost).
            reason = "zero"
        elif name == "cost_per_success":
            reason = "no successes"
        else:
            reason = "no data"
        return MetricComparison(
            metric=name,
            kind="relative",
            baseline=b_val,
            candidate=c_val,
            delta=None,
            n_cases=n,
            note=f"undefined: {reason} in the {side}",
        )
    delta = c_val / b_val - 1
    iv: Interval | None = None
    if note is None:
        iv = paired_relative_change(b_stat, c_stat, n, idx(n), confidence=cfg.stats.confidence)
        if iv is None:
            note = "undefined in too many resamples"
    return MetricComparison(
        metric=name,
        kind="relative",
        baseline=b_val,
        candidate=c_val,
        delta=delta,
        ci_low=iv.low if iv else None,
        ci_high=iv.high if iv else None,
        n_cases=n,
        note=note,
    )


def _flipped(base: RunData, cand: RunData, threshold: float) -> list[FlippedCase]:
    b = base.case_means("answer_correctness")
    c = cand.case_means("answer_correctness")
    return [
        FlippedCase(case_id=i, baseline_mean=b[i], candidate_mean=c[i], trace_ids=cand.trace_ids(i))
        for i in sorted(set(b) & set(c))
        if b[i] >= threshold > c[i]
    ]


def _rates(data: RunData, cfg: GateConfig) -> Rates:
    return Rates(
        runs=len(data.rows),
        infra_error_rate=data.infra_rate(),
        judge_error_rate=data.run.judge_error_rate,
        agent_failure_rate=data.failure_rate(cfg.policy.agent_failure_kinds),
    )
