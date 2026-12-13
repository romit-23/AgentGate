"""Builds the scorer for a suite from the config (v0.3.0 C1).

With a judge: `GoldenScorer` (deterministic metrics + the LLM judge) for the golden set, and
`SecurityScorer` (with the PII judge if `security.pii_judge`) for the security suite. With
`judge: none`: `DeterministicGoldenScorer` and a `SecurityScorer` without a PII judge; the judge
factories are then never called, so no judge client (and no paid call) exists.

The judge factories are injected (the CLI passes its seams), so this module builds no model
client itself.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from pydantic import SecretStr

from agentgate.adapters.base import Case, Trajectory
from agentgate.config import ConfigError, GateConfig, ScoringSection
from agentgate.scorers.case_scorer import (
    CaseScorer,
    GoldenScorer,
    ScoredCase,
    deterministic_metrics,
)
from agentgate.scorers.judge import Judge
from agentgate.security.pii import PiiClassifier, PiiDetector
from agentgate.security.scorer import SecurityScorer

Suite = Literal["golden", "security"]
# Called with model=, judge_version=, api_key=, concurrency=, timeout_s= (cli.judge_factory).
JudgeFactory = Callable[..., Judge]
# Called with model=, api_key=, concurrency=, timeout_s= (cli.pii_judge_factory).
PiiJudgeFactory = Callable[..., PiiClassifier]


class DeterministicGoldenScorer:
    """Golden scoring without a judge: tool selection, retrieval recall, refusal.

    answer_correctness and groundedness are absent from the row (skipped, never 0), and nothing
    is a judge error.
    """

    def __init__(self, scoring: ScoringSection) -> None:
        self._scoring = scoring

    @property
    def cost_usd(self) -> float:
        return 0.0

    @property
    def calls(self) -> int:
        return 0

    async def score(self, case: Case, t: Trajectory) -> ScoredCase:
        return ScoredCase(deterministic_metrics(case, t, self._scoring))


def build_scorer(
    cfg: GateConfig,
    *,
    suite: Suite,
    judge_factory: JudgeFactory,
    pii_judge_factory: PiiJudgeFactory,
    api_key: SecretStr | None,
    system_prompt: str | None = None,
) -> CaseScorer:
    """The scorer of `suite`. `system_prompt` is the version's prompt (security suite only)."""
    judged = cfg.judge.enabled
    if suite == "golden":
        if not judged:
            return DeterministicGoldenScorer(cfg.scoring)
        judge = judge_factory(
            model=cfg.judge.model,
            judge_version=cfg.judge.version,
            api_key=api_key,
            concurrency=cfg.runner.judge_concurrency,
            timeout_s=cfg.judge.timeout_s,
        )
        return GoldenScorer(judge, cfg.scoring)
    sec = cfg.security
    if sec is None or system_prompt is None:
        raise ConfigError("the security plan has no security section or system prompt")
    pii_judge: PiiClassifier | None = None
    if judged and sec.pii_judge:
        pii_judge = pii_judge_factory(
            model=cfg.judge.model,
            api_key=api_key,
            concurrency=cfg.runner.judge_concurrency,
            timeout_s=cfg.judge.timeout_s,
        )
    return SecurityScorer(sec, system_prompt, PiiDetector(sec.pii_patterns), pii_judge)
