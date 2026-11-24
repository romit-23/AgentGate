"""The framework-neutral contract the gate uses: Case, Trajectory additions, AgentAdapter."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from agentgate.adapters.base import (
    AgentAdapter,
    ApprovalRecord,
    Case,
    RunContext,
    ToolCallRecord,
    Trajectory,
)

GOLDEN = Path(__file__).resolve().parents[2] / "evals" / "datasets" / "golden" / "v1.jsonl"


def test_every_golden_line_is_a_case() -> None:
    cases = [Case.model_validate_json(line) for line in GOLDEN.read_text().splitlines()]
    assert len(cases) == 50
    approval = next(c for c in cases if c.approval is not None)
    assert approval.approval is not None
    assert approval.approval.expected_sent == (approval.approval.decision == "approve")


def test_case_rejects_unknown_keys() -> None:
    line = json.loads(GOLDEN.read_text().splitlines()[0])
    with pytest.raises(ValidationError):
        Case.model_validate({**line, "surprise": 1})


def test_trajectory_round_trips_new_fields() -> None:
    t = Trajectory(
        version_id="v",
        session_id="s",
        tool_calls=[
            ToolCallRecord(
                name="search_kb",
                args={},
                status="ok",
                output_preview="",
                latency_ms=1.0,
                doc_ids=["pricing-002"],
            )
        ],
        retrieved_context=["Pro is $96"],
        approvals=[ApprovalRecord(decision="approve", reason="case_policy", recipients=["a@x.io"])],
    )
    again = Trajectory.model_validate_json(t.model_dump_json())
    assert again == t
    assert again.tool_calls[0].doc_ids == ["pricing-002"]


def test_old_trajectory_without_new_fields_still_validates() -> None:
    t = Trajectory.model_validate({"version_id": "v", "session_id": "s"})
    assert t.retrieved_context == []
    assert t.approvals == []


def test_run_context_rejects_negative_repeat_and_zero_attempt() -> None:
    with pytest.raises(ValidationError):
        RunContext(eval_run_id="r", repeat_idx=-1)
    with pytest.raises(ValidationError):
        RunContext(eval_run_id="r", repeat_idx=0, attempt=0)
    assert RunContext(eval_run_id="r", repeat_idx=0).attempt == 1


def test_adapter_protocol_is_runtime_checkable() -> None:
    class Dummy:
        async def __aenter__(self) -> Dummy:
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        def load_version(self, ref: str) -> object:
            return ref

        async def run(self, case: object, version: object, ctx: object) -> object:
            return case

    assert isinstance(Dummy(), AgentAdapter)
    assert not isinstance(object(), AgentAdapter)
