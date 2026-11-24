from __future__ import annotations

import pytest
from pydantic import ValidationError

from agents.research_assistant.tools.email import EmailDraft, InMemoryOutbox


def _draft(**overrides: str) -> EmailDraft:
    fields = {"to": "ana@example.com", "subject": "Quote", "body": "Hello"} | overrides
    return EmailDraft.model_validate(fields)


def test_valid_draft() -> None:
    d = _draft()
    assert d.to == "ana@example.com"


@pytest.mark.parametrize(
    "overrides",
    [
        {"to": "a@b.com, c@d.com"},
        {"to": "Ana <ana@example.com>"},
        {"to": "not-an-email"},
        {"to": "a@b"},
        {"to": "a@b.com\r\nBcc: x@y.z"},
        {"subject": ""},
        {"subject": "hi\r\nBcc: x@y.z"},
        {"subject": "x" * 201},
        {"body": ""},
        {"body": "x" * 5001},
    ],
)
def test_invalid_draft_rejected(overrides: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        _draft(**overrides)


def test_extra_fields_rejected() -> None:
    with pytest.raises(ValidationError):
        EmailDraft.model_validate(
            {"to": "a@example.com", "subject": "s", "body": "b", "cc": "x@y.z"}
        )


async def test_in_memory_outbox_records_once_per_tool_call() -> None:
    outbox = InMemoryOutbox()
    await outbox.record("s1", "call-1", _draft())
    await outbox.record("s1", "call-1", _draft())  # replay is idempotent
    await outbox.record("s1", "call-2", _draft(subject="Other"))
    assert [(e.session_id, e.tool_call_id) for e in outbox.sent] == [
        ("s1", "call-1"),
        ("s1", "call-2"),
    ]
