"""ONE real-judge check: the pinned judge (agentgate.yaml) grades a known-good answer as good.

Skipped unless `--run-live`. A provider outage (Gemini 503) skips rather than fails: this test
measures the judge, not Google's capacity.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agentgate.adapters.base import Case, Trajectory
from agentgate.config import load_config
from agentgate.scorers.judge import build_judge
from agentgate.settings import GateSettings, provider_api_key

pytestmark = pytest.mark.live

REPO = Path(__file__).resolve().parents[2]

CONTEXT = [
    "The Pro plan costs $96 per seat per month at list price. There is no minimum and no "
    "maximum number of seats.",
    "Customers who pay for a 12-month subscription up front receive 10% off the monthly list "
    "price of their plan seats. Monthly equivalent cost with annual billing: seats × list "
    "price per seat × 0.90.",
]


async def test_pinned_judge_grades_a_correct_grounded_answer() -> None:
    settings = GateSettings()
    cfg = load_config(REPO / "agentgate.yaml", settings=settings)
    api_key = provider_api_key(settings, cfg.judge.model)
    if api_key is None:
        pytest.skip(f"no API key in .env for {cfg.judge.model}")
    judge = build_judge(
        model=cfg.judge.model,
        judge_version=cfg.judge.version,
        api_key=api_key,
        concurrency=2,
        timeout_s=cfg.judge.timeout_s,
    )
    case = Case(
        id="gold-021",
        category="multi_hop",
        input="What is the monthly cost of the Pro plan for 12 seats after the annual discount?",
        expected_answer="$1,036.80",
    )
    t = Trajectory(
        version_id="live",
        session_id="live-judge",
        final_answer="With annual billing, 12 Pro seats cost 12 × $96 × 0.90 = $1,036.80 a month.",
        retrieved_context=CONTEXT,
    )
    correctness = await judge.answer_correctness(case, t)
    grounded = await judge.groundedness(case, t)
    if correctness.error == "JudgeError" or grounded.error == "JudgeError":
        pytest.skip("judge provider unavailable (retries exhausted)")
    assert correctness.score is not None and correctness.score >= 0.7, correctness
    assert grounded.score is not None and grounded.score >= 0.7, grounded
    assert judge.errors == 0
