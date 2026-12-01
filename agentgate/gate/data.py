"""A stored eval run as the gate reads it back: one row per (case, repeat), plus the run header.

The helpers mirror `agentgate/scorers/aggregate.py`, so the gate compares exactly what a run
reports:
- Quality metrics come from non-infra rows only, and a None value is "not measured", never 0.
- Latency counts rows with a trajectory that are not infra errors, plus agent timeouts.
- Cost counts every row, infra errors included. For infra rows only the final attempt's
  trajectory cost is stored, so their retry cost is slightly understated.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from statistics import fmean
from typing import Literal

from pydantic import BaseModel

from agentgate.adapters.base import AgentVersion
from agentgate.scorers.aggregate import TIMEOUT_KIND


class CaseRow(BaseModel):
    """One `case_results` row."""

    case_id: str
    repeat_idx: int
    metrics: dict[str, float | None]
    infra_error: bool
    error: str | None = None
    trace_id: str | None = None
    latency_s: float | None = None  # from the trajectory; None when there is none
    cost_usd: float = 0.0  # agent cost of the row (the trajectory's cost for infra rows)


class StoredRun(BaseModel):
    """One `eval_runs` row, with the version's model and embedding model."""

    run_id: str
    version_id: str
    model: str
    embedding_model: str | None = None
    dataset_id: str
    judge_fingerprint: str
    git_sha: str
    repeats: int
    case_count: int | None = None
    case_limit: int | None = None
    status: str
    cost_usd: float = 0.0
    judge_cost_usd: float = 0.0
    judge_error_rate: float = 0.0  # from eval_runs.metrics_json
    finished_at: str | None = None


@dataclass(frozen=True)
class RunData:
    run: StoredRun
    rows: list[CaseRow]

    def _scored(self) -> list[CaseRow]:
        return [r for r in self.rows if not r.infra_error]

    def case_values(self, metric: str) -> dict[str, list[float]]:
        out: dict[str, list[float]] = defaultdict(list)
        for r in self._scored():
            value = r.metrics.get(metric)
            if value is not None:
                out[r.case_id].append(float(value))
        return dict(out)

    def case_means(self, metric: str) -> dict[str, float]:
        return {case: fmean(vals) for case, vals in self.case_values(metric).items()}

    def latencies(self) -> dict[str, list[float]]:
        out: dict[str, list[float]] = defaultdict(list)
        for r in self.rows:
            if r.latency_s is not None and (not r.infra_error or r.error == TIMEOUT_KIND):
                out[r.case_id].append(r.latency_s)
        return dict(out)

    def costs(self) -> dict[str, list[float]]:
        out: dict[str, list[float]] = defaultdict(list)
        for r in self.rows:
            out[r.case_id].append(r.cost_usd)
        return dict(out)

    def successes(self, threshold: float) -> dict[str, list[float]]:
        """Per scored row: 1.0 if answer_correctness >= threshold, else 0.0 (None counts as 0)."""
        out: dict[str, list[float]] = defaultdict(list)
        for r in self._scored():
            score = r.metrics.get("answer_correctness")
            out[r.case_id].append(1.0 if score is not None and score >= threshold else 0.0)
        return dict(out)

    def infra_rate(self) -> float:
        return sum(r.infra_error for r in self.rows) / len(self.rows) if self.rows else 0.0

    def failure_rate(self, kinds: Collection[str]) -> float:
        """Share of all case-runs that ended in an agent failure (e.g. step or token limit)."""
        if not self.rows:
            return 0.0
        failed = sum(1 for r in self._scored() if r.error is not None and r.error in kinds)
        return failed / len(self.rows)

    def trace_ids(self, case_id: str) -> list[str]:
        return [r.trace_id for r in self.rows if r.case_id == case_id and r.trace_id]


# "planned": the worker was asked for the version and the estimate only (nothing was scored).
WorkerOutcome = Literal[
    "cached", "completed", "budget_exceeded", "failed", "over_estimate", "planned"
]


class SuiteResult(BaseModel):
    """The security suite's run for one version (its own eval run, ADR 0005)."""

    outcome: WorkerOutcome
    run_id: str | None = None
    estimate_usd: float | None = None
    estimate_source: str | None = None
    cost_usd: float = 0.0
    judge_cost_usd: float = 0.0


class WorkerResult(BaseModel):
    """What a scoring worker (`agentgate _score`) reports back to the gate.

    `outcome` and `run_id` are the golden run's. `security` is the security suite's run (None when
    no suite is configured, or when golden scoring was unusable). `estimate_usd`, `cost_usd` and
    `judge_cost_usd` cover BOTH suites: they are what this version cost the gate run.
    """

    outcome: WorkerOutcome
    run_id: str | None = None
    version: AgentVersion
    estimate_usd: float | None = None
    estimate_source: str | None = None
    cost_usd: float = 0.0
    judge_cost_usd: float = 0.0
    security: SuiteResult | None = None
