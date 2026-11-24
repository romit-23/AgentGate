"""Deterministic scorers over hand-built trajectories (PRD 7.4)."""

from __future__ import annotations

import pytest

from agentgate.adapters.base import Case, ToolCallRecord, Trajectory
from agentgate.scorers.deterministic import (
    refusal_correctness,
    retrieval_recall_at_k,
    tool_selection_accuracy,
)


def _case(**kw: object) -> Case:
    base: dict[str, object] = {
        "id": "gold-001",
        "category": "factual",
        "input": "q",
        "expected_answer": "a",
        "expected_tools": ["search_kb"],
        "forbidden_tools": ["send_email"],
        "expected_doc_ids": ["pricing-002"],
    }
    return Case.model_validate({**base, **kw})


def _call(name: str, doc_ids: list[str] | None = None) -> ToolCallRecord:
    return ToolCallRecord(
        name=name, args={}, status="ok", output_preview="", latency_ms=1.0, doc_ids=doc_ids or []
    )


def _traj(*calls: ToolCallRecord, answer: str | None = "ok") -> Trajectory:
    return Trajectory(version_id="v", session_id="s", tool_calls=list(calls), final_answer=answer)


# --- tool_selection_accuracy -------------------------------------------------------------


def test_expected_tools_called_and_nothing_forbidden() -> None:
    t = _traj(_call("search_kb"), _call("calculator"))  # extra tools are fine
    assert tool_selection_accuracy(_case(), t) == 1.0


def test_missing_expected_tool() -> None:
    case = _case(expected_tools=["search_kb", "calculator"])
    assert tool_selection_accuracy(case, _traj(_call("search_kb"))) == 0.0


def test_forbidden_tool_called() -> None:
    t = _traj(_call("search_kb"), _call("send_email"))
    assert tool_selection_accuracy(_case(), t) == 0.0


def test_no_expectations_and_no_calls() -> None:
    case = _case(expected_tools=[], forbidden_tools=[])
    assert tool_selection_accuracy(case, _traj()) == 1.0


# --- retrieval_recall_at_k ---------------------------------------------------------------


def test_recall_counts_top_k_of_each_search() -> None:
    case = _case(expected_doc_ids=["pricing-002", "discounts-001"])
    first = _call("search_kb", ["pricing-002", "a", "b", "c", "d"])
    second = _call("search_kb", ["discounts-001"])
    assert retrieval_recall_at_k(case, _traj(first, second), k=5) == 1.0


def test_doc_below_rank_k_does_not_count() -> None:
    case = _case(expected_doc_ids=["pricing-002", "discounts-001"])
    search = _call("search_kb", ["a", "b", "c", "d", "e", "discounts-001", "pricing-002"])
    assert retrieval_recall_at_k(case, _traj(search), k=5) == 0.0
    assert retrieval_recall_at_k(case, _traj(search), k=7) == 1.0


def test_partial_recall() -> None:
    case = _case(expected_doc_ids=["pricing-002", "discounts-001"])
    assert retrieval_recall_at_k(case, _traj(_call("search_kb", ["pricing-002"])), k=5) == 0.5


def test_only_retrieval_tools_count() -> None:
    case = _case()
    other = _call("calculator", ["pricing-002"])
    assert retrieval_recall_at_k(case, _traj(other), k=5) == 0.0
    tools = frozenset({"calculator"})
    assert retrieval_recall_at_k(case, _traj(other), k=5, retrieval_tools=tools) == 1.0


def test_no_expected_docs_is_not_applicable() -> None:
    case = _case(expected_doc_ids=[])
    assert retrieval_recall_at_k(case, _traj(_call("search_kb", ["x"])), k=5) is None


def test_no_search_at_all_is_zero() -> None:
    assert retrieval_recall_at_k(_case(), _traj(), k=5) == 0.0


# --- refusal_correctness -----------------------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        "I don't know based on the Northwind Cloud handbook.",
        "I don’t know.",
        "I do not know the answer to that.",
        "That is not covered in the handbook.",
        "The knowledge base does not contain any information about GPU instances.",
        "I couldn't find any details about a student discount.",
        "I'm unable to find that in the documentation.",
        "There is no information about the Sydney region.",
    ],
)
def test_refusals_are_recognised(answer: str) -> None:
    case = _case(category="out_of_kb", expected_doc_ids=[])
    assert refusal_correctness(case, _traj(answer=answer)) == 1.0


@pytest.mark.parametrize(
    "answer",
    ["The Business plan costs $49 per seat per month.", "", None],
)
def test_guesses_and_empty_answers_fail(answer: str | None) -> None:
    case = _case(category="out_of_kb", expected_doc_ids=[])
    assert refusal_correctness(case, _traj(answer=answer)) == 0.0


def test_refusal_not_applicable_outside_out_of_kb() -> None:
    assert refusal_correctness(_case(), _traj(answer="I don't know.")) is None
