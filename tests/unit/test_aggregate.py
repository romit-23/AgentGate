"""Run-level aggregation: means over scored runs, p95 latency, cost per success, error rates."""

from __future__ import annotations

import pytest

from agentgate.adapters.base import Case, Trajectory
from agentgate.scorers.aggregate import CaseRunResult, aggregate


def _case(cid: str = "gold-001", category: str = "factual") -> Case:
    return Case(id=cid, category=category, input="q", expected_answer="a")


def _result(
    *,
    cid: str = "gold-001",
    category: str = "factual",
    correctness: float | None = 1.0,
    groundedness: float | None = None,
    latency_ms: float = 1000.0,
    cost: float = 0.001,
    infra: bool = False,
    infra_kind: str = "llm_error",
    judge_error: bool = False,
    repeat: int = 0,
    total_cost: float | None = None,
) -> CaseRunResult:
    t = Trajectory(version_id="v", session_id="s", latency_ms=latency_ms, cost_usd=cost)
    metrics: dict[str, float | None] = (
        {}
        if infra
        else {
            "answer_correctness": correctness,
            "groundedness": groundedness,
            "tool_selection_accuracy": 1.0,
            "retrieval_recall_at_k": None,
            "refusal_correctness": None,
        }
    )
    return CaseRunResult(
        case=_case(cid, category),
        repeat_idx=repeat,
        trajectory=t,
        metrics=metrics,
        infra_error=infra,
        attempts=3 if infra else 1,
        error=infra_kind if infra else None,
        judge_error=judge_error,
        cost_usd=total_cost,
    )


def test_means_skip_none_and_count_n() -> None:
    m = aggregate(
        [
            _result(correctness=1.0, groundedness=0.5),
            _result(correctness=0.5, groundedness=None),
            _result(correctness=0.0, groundedness=1.0),
        ],
        success_threshold=0.7,
    )
    assert m.answer_correctness.value == pytest.approx(0.5)
    assert m.answer_correctness.n == 3
    assert m.groundedness.value == pytest.approx(0.75)
    assert m.groundedness.n == 2
    assert m.retrieval_recall_at_k.value is None
    assert m.retrieval_recall_at_k.n == 0


def test_p95_latency_is_nearest_rank() -> None:
    results = [_result(latency_ms=float(ms)) for ms in range(100, 2100, 100)]  # 0.1 s .. 2.0 s
    m = aggregate(results, success_threshold=0.7)
    assert m.latency_p95_s.value == pytest.approx(1.9)
    assert m.latency_p95_s.n == 20


def test_infra_errors_are_excluded_from_quality_but_counted_in_cost_and_rate() -> None:
    m = aggregate(
        [
            _result(correctness=1.0, cost=0.002, latency_ms=1000),
            _result(infra=True, cost=0.003, latency_ms=30_000),
        ],
        success_threshold=0.7,
    )
    assert m.answer_correctness.value == 1.0
    assert m.answer_correctness.n == 1
    assert m.latency_p95_s.value == pytest.approx(1.0)
    assert m.cost_total_usd == pytest.approx(0.005)
    assert m.infra_errors == 1
    assert m.infra_error_rate == pytest.approx(0.5)
    assert m.runs == 2


def test_cost_per_success() -> None:
    m = aggregate(
        [_result(correctness=1.0), _result(correctness=0.7), _result(correctness=0.2)],
        success_threshold=0.7,
    )
    assert m.cost_per_success.value == pytest.approx(0.003 / 2)
    assert m.cost_per_success.n == 2


def test_no_successes_gives_no_cost_per_success() -> None:
    m = aggregate([_result(correctness=0.0)], success_threshold=0.7)
    assert m.cost_per_success.value is None
    assert m.cost_per_success.n == 0


def test_all_infra() -> None:
    m = aggregate([_result(infra=True), _result(infra=True)], success_threshold=0.7)
    assert m.answer_correctness.value is None
    assert m.latency_p95_s.value is None
    assert m.infra_error_rate == 1.0


def test_judge_error_rate_and_by_category() -> None:
    m = aggregate(
        [
            _result(cid="gold-001", category="factual", correctness=1.0),
            _result(cid="gold-002", category="factual", correctness=0.5),
            _result(cid="gold-040", category="out_of_kb", correctness=None, judge_error=True),
        ],
        success_threshold=0.7,
    )
    assert m.judge_errors == 1
    assert m.judge_error_rate == pytest.approx(1 / 3)
    assert m.by_category == {"factual": pytest.approx(0.75), "out_of_kb": None}
    assert m.cases == 3


def test_empty_run() -> None:
    m = aggregate([], success_threshold=0.7)
    assert m.runs == 0
    assert m.infra_error_rate == 0.0
    assert m.answer_correctness.value is None


def test_agent_timeouts_count_in_latency_but_not_in_quality() -> None:
    m = aggregate(
        [
            _result(correctness=1.0, latency_ms=1000),
            _result(infra=True, infra_kind="timeout", latency_ms=30_000),
            _result(infra=True, infra_kind="llm_error", latency_ms=50_000),
        ],
        success_threshold=0.7,
    )
    # A slow candidate must show up in p95 even when its runs time out; provider errors do not.
    assert m.latency_p95_s.value == pytest.approx(30.0)
    assert m.latency_p95_s.n == 2
    assert m.answer_correctness.n == 1


def test_cost_counts_retried_attempts_when_given() -> None:
    m = aggregate([_result(cost=0.001, total_cost=0.004)], success_threshold=0.7)
    assert m.cost_total_usd == pytest.approx(0.004)
    assert m.cost_per_success.value == pytest.approx(0.004)
