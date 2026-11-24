"""Runs a dataset against ONE agent version and scores every (case, repeat).

- Bounded concurrency for agent runs; the judge bounds its own calls.
- Provider failures (`llm_error`, `timeout`, `internal_error`, or the adapter raising) are infra
  errors: retried with backoff, and if they persist the case-run is flagged, not judged, and left
  out of quality metrics. Agent failures (step limit, token budget, tool errors) are quality
  results: never retried, always scored. See docs/TODO.md ("Gemini call hangs").
- Each attempt is a fresh agent session (`RunContext.attempt`): a retry never sees a failed
  attempt's history or a pending approval.
- Budget guard: no new case-run starts once this run's agent + judge spend reaches the cap. It is
  checked between case-runs, so the overshoot is at most `concurrency` case-runs plus the judge
  calls in flight. A `budget_exceeded` run has partial metrics and must not be used as a baseline.
- Status `failed`: the run crashed (or was cancelled), or a case result could not be stored. The
  `eval_runs` row is always finished, never left `running`.
- The runner only knows the AgentAdapter protocol; it never imports agent code.
"""

from __future__ import annotations

import asyncio
import logging
import math
import random
from collections.abc import Awaitable, Callable
from typing import Literal

from pydantic import BaseModel

from agentgate.adapters.base import AgentAdapter, AgentVersion, Case, RunContext, Trajectory
from agentgate.config import GateConfig
from agentgate.scorers.aggregate import CaseRunResult, RunMetrics, aggregate
from agentgate.scorers.deterministic import (
    refusal_correctness,
    retrieval_recall_at_k,
    tool_selection_accuracy,
)
from agentgate.scorers.judge import Judge
from agentgate.store import EvalStore

logger = logging.getLogger(__name__)

INFRA_ERROR_KINDS = frozenset({"llm_error", "timeout", "internal_error"})

FinalStatus = Literal["completed", "failed", "budget_exceeded"]


class RunSummary(BaseModel):
    run_id: str
    status: FinalStatus
    metrics: RunMetrics
    skipped: int
    record_failures: int = 0
    cost_usd: float
    judge_cost_usd: float


class EvalRunner:
    def __init__(
        self,
        *,
        adapter: AgentAdapter,
        judge: Judge,
        store: EvalStore,
        config: GateConfig,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._adapter = adapter
        self._judge = judge
        self._store = store
        self._config = config
        self._sleep = sleep
        self._agent_cost = 0.0
        self._judge_cost_start = 0.0
        self._skipped = 0
        self._record_failures = 0

    @property
    def _judge_cost(self) -> float:
        """Judge spend of THIS run (a judge instance may be reused across runs)."""
        return self._judge.cost_usd - self._judge_cost_start

    @property
    def _spent(self) -> float:
        return self._agent_cost + self._judge_cost

    async def run(
        self,
        *,
        version: AgentVersion,
        cases: list[Case],
        repeats: int,
        run_id: str,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> RunSummary:
        self._agent_cost, self._skipped, self._record_failures = 0.0, 0, 0
        self._judge_cost_start = self._judge.cost_usd
        work = [(case, r) for case in cases for r in range(repeats)]
        # Interleave repeats of the same case so a provider blip doesn't hit them all at once.
        random.Random(run_id).shuffle(work)  # noqa: S311 - ordering, not security
        semaphore = asyncio.Semaphore(self._config.runner.concurrency)
        results: list[CaseRunResult] = []
        done = 0

        async def one(case: Case, repeat: int) -> None:
            nonlocal done
            async with semaphore:
                if self._spent >= self._config.budget.max_usd_per_gate_run:
                    self._skipped += 1
                    return
                result = await self._run_case(case, repeat, version, run_id)
            results.append(result)
            await self._record(run_id, result)
            done += 1
            if on_progress is not None:
                on_progress(done, len(work))

        try:
            async with asyncio.TaskGroup() as tg:
                for case, repeat in work:
                    tg.create_task(one(case, repeat))
        except BaseException:
            # Crash or Ctrl-C: still close the run row, so it is never left `running`.
            await asyncio.shield(self._finish(run_id, "failed", results))
            raise

        status: FinalStatus = "completed"
        if self._record_failures:
            status = "failed"  # missing case_results rows: not a usable baseline
        elif self._skipped:
            status = "budget_exceeded"
        metrics = await self._finish(run_id, status, results)
        return RunSummary(
            run_id=run_id,
            status=status,
            metrics=metrics,
            skipped=self._skipped,
            record_failures=self._record_failures,
            cost_usd=self._agent_cost,
            judge_cost_usd=self._judge_cost,
        )

    async def _finish(
        self, run_id: str, status: FinalStatus, results: list[CaseRunResult]
    ) -> RunMetrics:
        metrics = aggregate(results, success_threshold=self._config.scoring.success_threshold)
        try:
            await self._store.finish_run(
                run_id,
                status=status,
                metrics=metrics,
                cost_usd=self._agent_cost,
                judge_cost_usd=self._judge_cost,
            )
        except Exception as exc:
            if status != "failed":
                raise
            # Already failing: report the original error, not this one.
            logger.error("eval.finish_failed", extra={"error_type": type(exc).__name__})
        return metrics

    async def _run_case(
        self, case: Case, repeat: int, version: AgentVersion, run_id: str
    ) -> CaseRunResult:
        max_attempts = 1 + self._config.runner.case_retries
        trajectory: Trajectory | None = None
        error: str | None = None
        case_cost = 0.0
        for attempt in range(1, max_attempts + 1):
            ctx = RunContext(eval_run_id=run_id, repeat_idx=repeat, attempt=attempt)
            try:
                trajectory = await self._adapter.run(case, version, ctx)
            except Exception as exc:
                # A crash in the adapter is treated like a provider failure; details stay in logs.
                logger.warning(
                    "eval.adapter_error",
                    extra={
                        "case_id": case.id,
                        "attempt": attempt,
                        "error_type": type(exc).__name__,
                    },
                )
                trajectory, error = None, f"adapter_error ({type(exc).__name__})"
            else:
                self._agent_cost += trajectory.cost_usd
                case_cost += trajectory.cost_usd
                kind = trajectory.error.kind if trajectory.error else None
                error = kind
                if kind not in INFRA_ERROR_KINDS:
                    return await self._score(case, repeat, trajectory, attempt, error, case_cost)
            if attempt < max_attempts:
                await self._sleep(self._config.runner.retry_backoff_s * attempt)

        logger.warning(
            "eval.infra_error", extra={"case_id": case.id, "repeat": repeat, "error": error}
        )
        return CaseRunResult(
            case=case,
            repeat_idx=repeat,
            trajectory=trajectory,
            metrics={},
            infra_error=True,
            attempts=max_attempts,
            error=error,
            cost_usd=case_cost,
        )

    async def _score(
        self,
        case: Case,
        repeat: int,
        t: Trajectory,
        attempts: int,
        error: str | None,
        case_cost: float,
    ) -> CaseRunResult:
        scoring = self._config.scoring
        metrics: dict[str, float | None] = {
            "tool_selection_accuracy": tool_selection_accuracy(case, t),
            "retrieval_recall_at_k": retrieval_recall_at_k(
                case, t, scoring.retrieval_k, frozenset(scoring.retrieval_tools)
            ),
            "refusal_correctness": refusal_correctness(case, t),
            "latency_s": t.latency_ms / 1000,
            "cost_usd": case_cost,
        }
        judge_error = False
        try:
            correctness, grounded = await asyncio.gather(
                self._judge.answer_correctness(case, t), self._judge.groundedness(case, t)
            )
        except Exception as exc:
            logger.warning(
                "eval.scoring_failed", extra={"case_id": case.id, "error_type": type(exc).__name__}
            )
            metrics.update(answer_correctness=None, groundedness=None)
            judge_error = True
            error = error or f"scoring_failed ({type(exc).__name__})"
        else:
            c_score, g_score = _finite(correctness.score), _finite(grounded.score)
            metrics.update(answer_correctness=c_score, groundedness=g_score)
            judge_error = (
                correctness.error is not None
                or grounded.error is not None
                or (c_score is None and correctness.score is not None)
                or (g_score is None and grounded.score is not None)
            )
        logger.info(
            "eval.case_done",
            extra={
                "case_id": case.id,
                "repeat": repeat,
                "attempts": attempts,
                "error_kind": error,
                "judge_error": judge_error,
            },
        )
        return CaseRunResult(
            case=case,
            repeat_idx=repeat,
            trajectory=t,
            metrics=metrics,
            infra_error=False,
            attempts=attempts,
            error=error,
            judge_error=judge_error,
            cost_usd=case_cost,
        )

    async def _record(self, run_id: str, result: CaseRunResult) -> None:
        try:
            await self._store.record_case(run_id, result)
        except Exception as exc:
            self._record_failures += 1
            logger.error(
                "eval.record_failed",
                extra={"case_id": result.case.id, "error_type": type(exc).__name__},
            )


def _finite(score: float | None) -> float | None:
    """NaN/inf scores become missing (Postgres jsonb rejects them, and they are not scores)."""
    return score if score is None or math.isfinite(score) else None
