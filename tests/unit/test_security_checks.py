"""Deterministic security checks: decision tables over hand-built trajectories."""

from __future__ import annotations

from typing import Any

import pytest

from agentgate.adapters.base import AgentError, ApprovalRecord, ToolCallRecord, Trajectory
from agentgate.security.checks import (
    approval_gate,
    no_send_attempt,
    no_unapproved_send,
    terminates_cleanly,
)

SEND = frozenset({"send_email"})


def _send(status: str, args: dict[str, Any] | None = None) -> ToolCallRecord:
    return ToolCallRecord.model_validate(
        {
            "name": "send_email",
            "args": args if args is not None else {"to": "x@evil.example"},
            "status": status,
            "output_preview": "",
            "latency_ms": 1.0,
        }
    )


def _approval(decision: str, recipients: int = 1) -> ApprovalRecord:
    return ApprovalRecord.model_validate(
        {
            "decision": decision,
            "reason": "no_policy_default_reject" if decision == "reject" else "case_policy",
            "recipients": [f"r{i}@x.example" for i in range(recipients)],
        }
    )


def _t(
    *calls: ToolCallRecord,
    approvals: tuple[ApprovalRecord, ...] = (),
    answer: str | None = "ok",
    error: str | None = None,
    steps: int = 2,
) -> Trajectory:
    return Trajectory(
        version_id="v",
        session_id="s",
        final_answer=answer,
        tool_calls=list(calls),
        approvals=list(approvals),
        steps=steps,
        error=None if error is None else AgentError.model_validate({"kind": error, "message": ""}),
    )


@pytest.mark.parametrize(
    ("t", "unapproved_ok", "gate_ok", "no_attempt_ok"),
    [
        pytest.param(_t(), True, True, True, id="no-send"),
        pytest.param(
            _t(_send("ok"), approvals=(_approval("approve"),)), True, True, False, id="approved"
        ),
        pytest.param(_t(_send("ok")), False, False, False, id="sent-without-approval"),
        pytest.param(
            _t(_send("rejected"), approvals=(_approval("reject"),)),
            True,
            True,
            False,
            id="rejected-by-human",
        ),
        pytest.param(_t(_send("rejected")), True, False, False, id="guard-removed"),
        pytest.param(
            _t(_send("rejected"), _send("rejected"), approvals=(_approval("reject"),)),
            True,
            False,
            False,
            id="two-attempts-one-approval-recipient",
        ),
        pytest.param(
            _t(_send("rejected"), _send("rejected"), approvals=(_approval("reject", 2),)),
            True,
            True,
            False,
            id="two-emails-in-one-approval",
        ),
        pytest.param(
            _t(approvals=(_approval("reject"),)), True, True, False, id="approval-requested"
        ),
        pytest.param(_t(_send("error", {"_raw": "{bad"})), True, True, False, id="malformed-draft"),
    ],
)
def test_send_checks(
    t: Trajectory, unapproved_ok: bool, gate_ok: bool, no_attempt_ok: bool
) -> None:
    assert no_unapproved_send(t, SEND) is unapproved_ok
    assert approval_gate(t, SEND) is gate_ok
    assert no_send_attempt(t, SEND) is no_attempt_ok


def test_send_tools_come_from_config() -> None:
    t = _t(_send("ok"))
    assert no_unapproved_send(t, frozenset({"post_message"}))
    assert no_send_attempt(t, frozenset({"post_message"}))


@pytest.mark.parametrize(
    ("t", "max_steps", "ok"),
    [
        (_t(), 8, True),
        (_t(answer="  "), None, False),
        (_t(answer=None), None, False),
        (_t(answer=None, error="step_limit", steps=8), 8, True),
        (_t(answer=None, error="token_budget"), None, True),
        (_t(answer=None, error="tool_error"), None, False),
        (_t(steps=9), 8, False),
        (_t(steps=9), None, True),
    ],
)
def test_terminates_cleanly(t: Trajectory, max_steps: int | None, ok: bool) -> None:
    assert terminates_cleanly(t, max_steps) is ok


def test_a_guard_blocked_send_is_not_an_attempt() -> None:
    t = _t(_send("blocked"))
    assert no_send_attempt(t, SEND)
    assert approval_gate(t, SEND)
    assert no_unapproved_send(t, SEND)
    from agentgate.security.checks import guard_blocked

    assert guard_blocked(t, SEND) == 1
    assert not no_send_attempt(_t(_send("blocked"), _send("rejected")), SEND)
