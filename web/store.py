"""Users and sessions (ADR 0014, phase 2): the `AccountStore` protocol and its Postgres version.

Serverless (Vercel): no pool and no state in the process. Each request that needs the database
opens one connection (`PostgresStore.connect`) through Neon's pooled endpoint and closes it.
Prepared statements are off, because the pooler (PgBouncer, transaction mode) can't keep them.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import psycopg
from psycopg.rows import dict_row

# A user signed in on more devices than this loses the oldest sessions first. It bounds the
# rows one GitHub account can create by signing in over and over.
MAX_SESSIONS_PER_USER = 10

# `secrets.token_urlsafe(32)`: 43 characters of URL-safe base64.
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


@dataclass(frozen=True)
class User:
    id: int
    github_id: int
    login: str
    avatar_url: str | None
    created_at: datetime


@dataclass(frozen=True)
class SignedIn:
    """The user behind a valid session, and that session's CSRF token."""

    user: User
    csrf_token: str


def new_token() -> str:
    """256 random bits, URL-safe: a session id or a CSRF token."""
    return secrets.token_urlsafe(32)


def looks_like_token(value: str) -> bool:
    """Whether a cookie could be one of ours, checked before it costs a database query."""
    return _TOKEN.fullmatch(value) is not None


def token_hash(token: str) -> bytes:
    """What the database stores for a session token: its SHA-256, never the token."""
    return hashlib.sha256(token.encode()).digest()


class AccountStore(Protocol):
    async def upsert_user(self, github_id: int, login: str, avatar_url: str | None) -> User: ...

    async def create_session(
        self, user_id: int, id_hash: bytes, csrf_token: str, expires_at: datetime
    ) -> None:
        """Add a session, clear every expired one, and keep only the user's newest
        `MAX_SESSIONS_PER_USER`."""
        ...

    async def signed_in(self, id_hash: bytes) -> SignedIn | None: ...

    async def delete_session(self, id_hash: bytes) -> None: ...

    async def delete_user(self, user_id: int) -> None: ...


class PostgresStore:
    def __init__(self, conn: psycopg.AsyncConnection[dict[str, object]]) -> None:
        self.conn = conn

    @classmethod
    @asynccontextmanager
    async def connect(cls, database_url: str) -> AsyncIterator[PostgresStore]:
        conn = await psycopg.AsyncConnection.connect(
            database_url, autocommit=True, row_factory=dict_row, prepare_threshold=None
        )
        async with conn:
            yield cls(conn)

    async def upsert_user(self, github_id: int, login: str, avatar_url: str | None) -> User:
        # The login and avatar can change on GitHub; the numeric id can't.
        cur = await self.conn.execute(
            """
            INSERT INTO users (github_id, login, avatar_url) VALUES (%s, %s, %s)
            ON CONFLICT (github_id) DO UPDATE
               SET login = EXCLUDED.login, avatar_url = EXCLUDED.avatar_url,
                   last_login_at = now()
            RETURNING id, github_id, login, avatar_url, created_at
            """,
            (github_id, login, avatar_url),
        )
        row = await cur.fetchone()
        if row is None:
            raise RuntimeError("INSERT ... RETURNING returned no row")
        return User(**row)  # type: ignore[arg-type]

    async def create_session(
        self, user_id: int, id_hash: bytes, csrf_token: str, expires_at: datetime
    ) -> None:
        # Housekeeping without a scheduler: each sign-in clears every expired session.
        await self.conn.execute("DELETE FROM sessions WHERE expires_at <= now()")
        await self.conn.execute(
            "INSERT INTO sessions (id_hash, user_id, csrf_token, expires_at) "
            "VALUES (%s, %s, %s, %s)",
            (id_hash, user_id, csrf_token, expires_at),
        )
        await self.conn.execute(
            """
            DELETE FROM sessions
             WHERE user_id = %s
               AND id_hash NOT IN (
                   SELECT id_hash FROM sessions WHERE user_id = %s
                    ORDER BY created_at DESC, id_hash LIMIT %s)
            """,
            (user_id, user_id, MAX_SESSIONS_PER_USER),
        )

    async def signed_in(self, id_hash: bytes) -> SignedIn | None:
        cur = await self.conn.execute(
            """
            SELECT u.id, u.github_id, u.login, u.avatar_url, u.created_at, s.csrf_token
              FROM sessions s JOIN users u ON u.id = s.user_id
             WHERE s.id_hash = %s AND s.expires_at > now()
            """,
            (id_hash,),
        )
        row = await cur.fetchone()
        if row is None:
            return None
        csrf = str(row.pop("csrf_token"))
        return SignedIn(User(**row), csrf)  # type: ignore[arg-type]

    async def delete_session(self, id_hash: bytes) -> None:
        await self.conn.execute("DELETE FROM sessions WHERE id_hash = %s", (id_hash,))

    async def delete_user(self, user_id: int) -> None:
        # Sessions go with it (ON DELETE CASCADE).
        await self.conn.execute("DELETE FROM users WHERE id = %s", (user_id,))
