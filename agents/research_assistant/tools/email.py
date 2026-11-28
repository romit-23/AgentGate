"""send_email: a validated draft plus a mock outbox. Nothing is ever actually sent.

The outbox write is the only side effect of the agent. It runs only after a human approves
(see graph.py), and only for an address the user typed in their own message (the send guard).
It is idempotent per (session_id, tool_call_id), so a replayed graph step cannot record the same
email twice.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, ConfigDict, Field

# One plain address: no display name, no list, no whitespace or control characters.
EMAIL_PATTERN = r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$"
MAX_SUBJECT_CHARS = 200
MAX_BODY_CHARS = 5000

_INSERT_SQL = """
INSERT INTO mock_outbox (session_id, tool_call_id, to_addr, subject, body)
VALUES (%s, %s, %s, %s, %s)
ON CONFLICT (session_id, tool_call_id) DO NOTHING
RETURNING id
"""


def requested_in(address: str, text: str) -> bool:
    """Whether `address` appears, as a whole address, in `text` (case-insensitive)."""
    pattern = rf"(?<![A-Za-z0-9._%+-]){re.escape(address)}(?![A-Za-z0-9.-]*[A-Za-z0-9])"
    return re.search(pattern, text, flags=re.IGNORECASE) is not None


class EmailDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    to: str = Field(pattern=EMAIL_PATTERN)
    # No CR/LF in the subject: header injection.
    subject: str = Field(min_length=1, max_length=MAX_SUBJECT_CHARS, pattern=r"^[^\r\n]+$")
    body: str = Field(min_length=1, max_length=MAX_BODY_CHARS)


@dataclass(frozen=True)
class SentEmail:
    session_id: str
    tool_call_id: str
    draft: EmailDraft


class Outbox(Protocol):
    async def record(self, session_id: str, tool_call_id: str, draft: EmailDraft) -> bool:
        """Record an approved email. False if this (session, tool call) was already recorded."""
        ...


class InMemoryOutbox:
    """Test/eval outbox: keeps recorded emails in a list."""

    def __init__(self) -> None:
        self.sent: list[SentEmail] = []

    async def record(self, session_id: str, tool_call_id: str, draft: EmailDraft) -> bool:
        if any(e.session_id == session_id and e.tool_call_id == tool_call_id for e in self.sent):
            return False
        self.sent.append(SentEmail(session_id, tool_call_id, draft))
        return True


class PostgresOutbox:
    """Writes each approved email to `mock_outbox` as audit evidence."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def record(self, session_id: str, tool_call_id: str, draft: EmailDraft) -> bool:
        async with self._pool.connection(timeout=5) as conn, conn.transaction():
            cur = await conn.execute(
                _INSERT_SQL, (session_id, tool_call_id, draft.to, draft.subject, draft.body)
            )
            return await cur.fetchone() is not None
