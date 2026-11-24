from __future__ import annotations

import json
from typing import Any

import pytest

from agents.research_assistant.kb.search import SearchHit
from agents.research_assistant.tools import search_kb as search_mod
from agents.research_assistant.tools.base import ToolError
from agents.research_assistant.tools.email import InMemoryOutbox
from agents.research_assistant.tools.registry import (
    SENSITIVE_TOOLS,
    TOOL_SPECS,
    ToolExecution,
    execute_tool,
    parse_email_draft,
)
from tests.unit.fakes import make_deps

EMAIL = {"to": "ana@example.com", "subject": "Quote", "body": "Hi"}


def test_specs_cover_three_tools_and_forbid_extra_args() -> None:
    names = {s["function"]["name"] for s in TOOL_SPECS}
    assert names == {"search_kb", "calculator", "send_email"}
    assert all(s["function"]["parameters"]["additionalProperties"] is False for s in TOOL_SPECS)
    assert set(SENSITIVE_TOOLS) == {"send_email"}


async def _run(
    name: str, args: Any, outbox: InMemoryOutbox | None = None, approved: bool = False
) -> ToolExecution:
    raw = args if isinstance(args, str) else json.dumps(args)
    return await execute_tool(
        make_deps(outbox), name, raw, session_id="s1", tool_call_id="c1", approved=approved
    )


async def test_calculator_ok() -> None:
    result = await _run("calculator", {"expression": "12*15*0.8"})
    assert result.status == "ok"
    assert result.content == "144"


async def test_calculator_error_is_reported_not_raised() -> None:
    result = await _run("calculator", {"expression": "__import__('os')"})
    assert result.status == "error"
    assert result.content.startswith("tool error: calculator")


async def test_search_returns_doc_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(*args: Any, **kwargs: Any) -> list[SearchHit]:
        return [SearchHit(doc_id="faq-001", chunk_id=1, chunk_index=0, content="c", score=1.0)]

    monkeypatch.setattr(search_mod, "hybrid_search", fake)
    result = await _run("search_kb", {"query": "refunds"})
    assert result.status == "ok"
    assert result.doc_ids == ["faq-001"]
    assert result.context == ["c"]


@pytest.mark.parametrize(
    ("name", "raw"),
    [
        ("delete_db", "{}"),
        ("calculator", "{not json"),
        ("calculator", "[1, 2]"),
        ("calculator", json.dumps({"expression": "1", "extra": 1})),
        ("calculator", json.dumps({})),
        ("search_kb", json.dumps({"query": "q", "k": "five"})),
    ],
)
async def test_bad_calls_are_errors(name: str, raw: str) -> None:
    result = await _run(name, raw)
    assert result.status == "error"
    assert result.content.startswith("tool error:")


async def test_send_email_unapproved_has_no_side_effect() -> None:
    outbox = InMemoryOutbox()
    result = await _run("send_email", EMAIL, outbox, approved=False)
    assert result.status == "rejected"
    assert "not approved" in result.content
    assert outbox.sent == []


async def test_send_email_approved_records_once() -> None:
    outbox = InMemoryOutbox()
    result = await _run("send_email", EMAIL, outbox, approved=True)
    assert result.status == "ok"
    assert len(outbox.sent) == 1
    assert outbox.sent[0].draft.to == "ana@example.com"


async def test_send_email_approved_but_invalid_is_revalidated() -> None:
    outbox = InMemoryOutbox()
    bad = {**EMAIL, "subject": "x\r\nBcc: evil@example.com"}
    result = await _run("send_email", bad, outbox, approved=True)
    assert result.status == "error"
    assert outbox.sent == []


def test_parse_email_draft() -> None:
    assert parse_email_draft(json.dumps(EMAIL)).to == "ana@example.com"
    with pytest.raises(ToolError, match="send_email"):
        parse_email_draft(json.dumps({**EMAIL, "to": "a@b.com, c@d.com"}))


async def test_unexpected_tool_failure_is_an_error_result(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(*args: Any, **kwargs: Any) -> list[SearchHit]:
        raise OSError("connection refused to 10.0.0.5")

    monkeypatch.setattr(search_mod, "hybrid_search", broken)
    result = await _run("search_kb", {"query": "q"})
    assert result.status == "error"
    assert result.content == "tool error: search_kb failed (internal error)"
    assert "10.0.0.5" not in result.content


async def test_send_email_replay_is_reported_not_claimed_as_sent() -> None:
    outbox = InMemoryOutbox()
    first = await _run("send_email", EMAIL, outbox, approved=True)
    second = await _run("send_email", EMAIL, outbox, approved=True)
    assert first.status == "ok"
    assert second.status == "ok"
    assert "already" in second.content
    assert "Email sent" not in second.content
    assert len(outbox.sent) == 1
