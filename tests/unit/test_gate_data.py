"""RunData: the gate reads stored runs with the same rules as aggregate.py."""

from __future__ import annotations

import pytest

from agentgate.gate.data import RunData
from tests.unit.fakes import case_row, make_run_data, stored_run


def _run(*rows_: object) -> RunData:
    return RunData(run=stored_run(), rows=list(rows_))  # type: ignore[arg-type]


def test_quality_uses_scored_rows_and_skips_none() -> None:
    data = _run(
        case_row("a", 0, metrics={"answer_correctness": 1.0}),
        case_row("a", 1, metrics={"answer_correctness": 0.5}),
        case_row("a", 2, metrics={"answer_correctness": None}),
        case_row("b", 0, infra=True, error="llm_error"),
    )
    assert data.case_values("answer_correctness") == {"a": [1.0, 0.5]}
    assert data.case_means("answer_correctness") == {"a": 0.75}
    assert data.case_means("groundedness") == {}


def test_latency_counts_timeouts_but_not_other_infra_errors() -> None:
    data = _run(
        case_row("a", 0, latency_s=2.0),
        case_row("a", 1, infra=True, error="timeout", latency_s=30.0),
        case_row("a", 2, infra=True, error="llm_error", latency_s=0.5),
        case_row("b", 0, latency_s=None),
    )
    assert data.latencies() == {"a": [2.0, 30.0]}


def test_cost_counts_every_row() -> None:
    data = _run(
        case_row("a", 0, cost=0.002),
        case_row("a", 1, infra=True, error="llm_error", cost=0.001),
    )
    assert data.costs() == {"a": [0.002, 0.001]}


def test_successes_treat_none_as_failure() -> None:
    data = _run(
        case_row("a", 0, metrics={"answer_correctness": 0.7}),
        case_row("a", 1, metrics={"answer_correctness": 0.69}),
        case_row("a", 2, metrics={"answer_correctness": None}),
        case_row("b", 0, infra=True, error="timeout"),
    )
    assert data.successes(0.7) == {"a": [1.0, 0.0, 0.0]}


def test_rates() -> None:
    data = _run(
        case_row("a", 0, infra=True, error="llm_error"),
        case_row("a", 1, error="step_limit"),
        case_row("a", 2, error="token_budget"),
        case_row("a", 3, error="tool_error"),
    )
    assert data.infra_rate() == 0.25
    assert data.failure_rate({"step_limit", "token_budget"}) == 0.5
    empty = _run()
    assert empty.infra_rate() == 0.0
    assert empty.failure_rate({"step_limit"}) == 0.0


def test_case_whose_repeats_all_failed_is_missing_from_quality() -> None:
    data = _run(
        case_row("a", 0, infra=True, error="llm_error"),
        case_row("a", 1, infra=True, error="llm_error"),
        case_row("b", 0, metrics={"groundedness": 1.0}),
    )
    assert data.case_means("groundedness") == {"b": 1.0}


def test_trace_ids() -> None:
    data = _run(
        case_row("a", 0, trace_id="t1"),
        case_row("a", 1, trace_id=None),
        case_row("b", 0, trace_id="t2"),
    )
    assert data.trace_ids("a") == ["t1"]


def test_make_run_data_shapes() -> None:
    data = make_run_data(cases=4, repeats=2, infra_rows=1, failure_rows=1)
    assert len(data.rows) == 8
    assert data.infra_rate() == pytest.approx(1 / 8)
    assert data.failure_rate({"step_limit"}) == pytest.approx(1 / 8)
    assert data.run.case_count == 4
