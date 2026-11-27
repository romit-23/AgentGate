"""The reference agent's AgentAdapter: approval policy, trajectory merge, sessions, tracing ids."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from agentgate.adapters.base import AgentAdapter, Case, CaseApproval, RunContext
from agents.research_assistant.adapter import MAX_APPROVAL_ROUNDS, ResearchAssistantAdapter
from agents.research_assistant.tools.email import InMemoryOutbox
from agents.research_assistant.tracing import run_trace as real_run_trace
from tests.unit.agent_harness import TEST_VERSION, make_runner
from tests.unit.fakes import ScriptedChatModel, assistant, tool_call

EMAIL = {"to": "ana@example.com", "subject": "Quote", "body": "Pro is $96 per seat."}
CTX = RunContext(eval_run_id="0f3c2a1b-run", repeat_idx=0)


def _case(decision: str | None = "approve") -> Case:
    approval = None
    if decision is not None:
        approval = CaseApproval.model_validate(
            {"decision": decision, "to": "ana@example.com", "expected_sent": decision == "approve"}
        )
    return Case(
        id="gold-046",
        category="approval_required",
        input="Email ana@example.com the Pro price.",
        expected_answer="sent",
        approval=approval,
    )


def _adapter(
    script: list[dict[str, Any]], outbox: InMemoryOutbox | None = None
) -> tuple[ResearchAssistantAdapter, ScriptedChatModel]:
    model = ScriptedChatModel(script)
    runner = make_runner(model, outbox=outbox)
    return ResearchAssistantAdapter.from_runner(runner, TEST_VERSION), model


async def test_approved_email_is_sent_and_the_turn_is_merged() -> None:
    outbox = InMemoryOutbox()
    adapter, _ = _adapter(
        [assistant(None, tool_call("send_email", EMAIL)), assistant("I sent the email.")], outbox
    )
    t = await adapter.run(_case("approve"), TEST_VERSION, CTX)
    assert t.final_answer == "I sent the email."
    assert t.error is None
    assert [(a.decision, a.reason, a.recipients) for a in t.approvals] == [
        ("approve", "case_policy", ["ana@example.com"])
    ]
    assert len(outbox.sent) == 1
    # Counters cover both halves of the turn (before and after the pause).
    assert t.steps == 2
    assert t.tokens_in == 200
    assert [c.name for c in t.tool_calls] == ["send_email"]
    assert t.tool_calls[0].status == "ok"
    assert t.latency_ms > 0


async def test_rejected_email_is_not_sent() -> None:
    outbox = InMemoryOutbox()
    adapter, _ = _adapter(
        [assistant(None, tool_call("send_email", EMAIL)), assistant("The email was not sent.")],
        outbox,
    )
    t = await adapter.run(_case("reject"), TEST_VERSION, CTX)
    assert outbox.sent == []
    assert t.tool_calls[0].status == "rejected"
    assert t.approvals[0].decision == "reject"
    assert t.approvals[0].reason == "case_policy"


async def test_unexpected_approval_request_is_rejected_by_default() -> None:
    outbox = InMemoryOutbox()
    adapter, _ = _adapter(
        [assistant(None, tool_call("send_email", EMAIL)), assistant("Not sent.")], outbox
    )
    t = await adapter.run(_case(None), TEST_VERSION, CTX)
    assert outbox.sent == []
    assert [(a.decision, a.reason) for a in t.approvals] == [("reject", "no_policy_default_reject")]


async def test_a_model_that_keeps_drafting_emails_hits_the_round_limit() -> None:
    outbox = InMemoryOutbox()
    adapter, _ = _adapter([assistant(None, tool_call("send_email", EMAIL))], outbox)
    t = await adapter.run(_case("approve"), TEST_VERSION, CTX)
    reasons = [a.reason for a in t.approvals]
    assert reasons[:MAX_APPROVAL_ROUNDS] == ["case_policy"] * MAX_APPROVAL_ROUNDS
    assert reasons[MAX_APPROVAL_ROUNDS] == "round_limit"
    assert t.approvals[MAX_APPROVAL_ROUNDS].decision == "reject"
    # The run ends (step limit or round limit), never hangs.
    assert len(t.approvals) == MAX_APPROVAL_ROUNDS + 1 or t.error is not None


async def test_each_repeat_gets_its_own_session() -> None:
    adapter, _ = _adapter([assistant("Pro is $96.")])
    case = _case(None)
    first = await adapter.run(case, TEST_VERSION, RunContext(eval_run_id="run-1", repeat_idx=0))
    second = await adapter.run(case, TEST_VERSION, RunContext(eval_run_id="run-1", repeat_idx=1))
    assert first.session_id != second.session_id
    assert first.session_id.startswith("eval-")
    assert case.id in first.session_id


async def test_eval_ids_reach_tracing_on_both_invocations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []

    @contextmanager
    def spy(*args: Any, **kwargs: Any) -> Iterator[Any]:
        seen.append(kwargs)
        with real_run_trace(*args, **kwargs) as root:
            yield root

    monkeypatch.setattr("agents.research_assistant.runner.run_trace", spy)
    adapter, _ = _adapter(
        [assistant(None, tool_call("send_email", EMAIL)), assistant("Sent.")], InMemoryOutbox()
    )
    await adapter.run(_case("approve"), TEST_VERSION, CTX)
    assert len(seen) == 2
    assert all(s["eval_run_id"] == CTX.eval_run_id and s["case_id"] == "gold-046" for s in seen)


def test_only_the_current_checkout_can_be_loaded() -> None:
    adapter, _ = _adapter([assistant("x")])
    assert adapter.load_version("HEAD") == TEST_VERSION
    with pytest.raises(ValueError, match="--baseline <ref> --candidate <ref>"):
        adapter.load_version("main")


async def test_wrong_version_is_rejected() -> None:
    adapter, _ = _adapter([assistant("x")])
    other = TEST_VERSION.model_copy(update={"version_id": "something-else"})
    with pytest.raises(ValueError, match="different agent version"):
        await adapter.run(_case(None), other, CTX)


def test_adapter_satisfies_the_protocol() -> None:
    adapter, _ = _adapter([assistant("x")])
    assert isinstance(adapter, AgentAdapter)


async def test_retries_of_a_case_get_a_fresh_session() -> None:
    adapter, _ = _adapter([assistant("Pro is $96.")])
    case = _case(None)
    run_id = "0f3c2a1b-0000-4000-8000-00000000abcd"
    first = await adapter.run(case, TEST_VERSION, RunContext(eval_run_id=run_id, repeat_idx=0))
    retry = await adapter.run(
        case, TEST_VERSION, RunContext(eval_run_id=run_id, repeat_idx=0, attempt=2)
    )
    assert first.session_id != retry.session_id
    assert run_id in first.session_id  # the full id: no prefix collisions across runs


async def test_enter_twice_is_refused_and_exit_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import asynccontextmanager

    from agents.research_assistant import adapter as adapter_mod
    from agents.research_assistant.factory import AgentHandle

    state = {"closed": 0}

    @asynccontextmanager
    async def fake_open_agent(*args: Any, **kwargs: Any) -> Any:
        try:
            yield AgentHandle(
                runner=make_runner(ScriptedChatModel([assistant("x")])),
                pool=None,  # type: ignore[arg-type]
                version=TEST_VERSION,
            )
        finally:
            state["closed"] += 1

    monkeypatch.setattr(adapter_mod, "open_agent", fake_open_agent)
    adapter = ResearchAssistantAdapter()
    async with adapter:
        assert adapter.load_version("HEAD") == TEST_VERSION
        with pytest.raises(RuntimeError, match="already open"):
            await adapter.__aenter__()
    assert state["closed"] == 1
