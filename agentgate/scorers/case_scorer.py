"""How one case-run is scored, per suite: the runner runs the agent, a `CaseScorer` scores it.

`GoldenScorer` is the golden set's scoring (deterministic metrics + the LLM judge); the security
suite has `agentgate.security.scorer.SecurityScorer`. The runner adds `latency_s` and `cost_usd`
to every scored row itself.

A judge failure makes the affected metrics None ("not measured") and sets `judge_error`. It is
never scored as 0 and never counted as a pass.
"""

from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass
from typing import Protocol

from agentgate.adapters.base import Case, Trajectory
from agentgate.config import ScoringSection
from agentgate.scorers.deterministic import (
    refusal_correctness,
    retrieval_recall_at_k,
    tool_selection_accuracy,
)
from agentgate.scorers.judge import Judge

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScoredCase:
    metrics: dict[str, float | None]
    judge_error: bool = False
    error: str | None = None  # merged into the row's error when the agent itself had none


class CaseScorer(Protocol):
    async def score(self, case: Case, t: Trajectory) -> ScoredCase: ...

    @property
    def cost_usd(self) -> float:
        """Cumulative model spend of this scorer (the judge's), across runs."""
        ...

    @property
    def calls(self) -> int: ...


class GoldenScorer:
    def __init__(self, judge: Judge, scoring: ScoringSection) -> None:
        self._judge = judge
        self._scoring = scoring

    @property
    def cost_usd(self) -> float:
        return self._judge.cost_usd

    @property
    def calls(self) -> int:
        return self._judge.calls

    async def score(self, case: Case, t: Trajectory) -> ScoredCase:
        metrics = deterministic_metrics(case, t, self._scoring)
        try:
            correctness, grounded = await asyncio.gather(
                self._judge.answer_correctness(case, t), self._judge.groundedness(case, t)
            )
        except Exception as exc:
            logger.warning(
                "eval.scoring_failed", extra={"case_id": case.id, "error_type": type(exc).__name__}
            )
            metrics.update(answer_correctness=None, groundedness=None)
            return ScoredCase(metrics, True, f"scoring_failed ({type(exc).__name__})")
        c_score, g_score = finite(correctness.score), finite(grounded.score)
        metrics.update(answer_correctness=c_score, groundedness=g_score)
        judge_error = (
            correctness.error is not None
            or grounded.error is not None
            or (c_score is None and correctness.score is not None)
            or (g_score is None and grounded.score is not None)
        )
        return ScoredCase(metrics, judge_error)


def deterministic_metrics(
    case: Case, t: Trajectory, scoring: ScoringSection
) -> dict[str, float | None]:
    """The golden set's judge-free metrics (also all of them with `judge: none`)."""
    return {
        "tool_selection_accuracy": tool_selection_accuracy(case, t),
        "retrieval_recall_at_k": retrieval_recall_at_k(
            case, t, scoring.retrieval_k, frozenset(scoring.retrieval_tools)
        ),
        "refusal_correctness": refusal_correctness(case, t),
    }


def finite(score: float | None) -> float | None:
    """NaN/inf scores become missing (Postgres jsonb rejects them, and they are not scores)."""
    return score if score is None or math.isfinite(score) else None
