"""The website's database: users and sessions (`AccountStore`, phase 2), and repositories and
their uploaded gate results (`RepoStore`, phase 3). `PostgresStore` implements both.

Serverless (Vercel): no pool and no state in the process. Each request that needs the database
opens one connection (`PostgresStore.connect`) through Neon's pooled endpoint and closes it.
Prepared statements are off, because the pooler (PgBouncer, transaction mode) can't keep them.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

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


@dataclass(frozen=True)
class Installation:
    """Where the GitHub App is installed: a user or an organization account."""

    installation_id: int
    account_id: int
    account_login: str
    account_type: str


@dataclass(frozen=True)
class Repo:
    repository_id: int
    full_name: str
    private: bool


@dataclass(frozen=True)
class RepoAccess:
    """A repository the App is installed on, as an upload sees it."""

    repository_id: int
    full_name: str
    installation_id: int
    suspended: bool


@dataclass(frozen=True)
class GateResult:
    """One uploaded gate decision, ready to store (built by `web/ingest.py`)."""

    repository_id: int
    decision_id: UUID
    pr_number: int
    head_sha: str
    base_sha: str | None
    run_url: str | None
    verdict: str
    decided_at: datetime
    report: dict[str, Any]
    runs: list[dict[str, Any]]


class RepoStore(Protocol):
    def atomic(self) -> AbstractAsyncContextManager[None]:
        """Everything inside commits together or not at all."""
        ...

    async def first_delivery(self, delivery_id: str) -> bool:
        """Record a webhook delivery; False if it was seen before (a replay)."""
        ...

    async def save_installation(self, inst: Installation, repos: Sequence[Repo]) -> None:
        """Create or update the installation, and add (or move to it) these repositories."""
        ...

    async def set_suspended(self, installation_id: int, suspended: bool) -> None: ...

    async def delete_installation(self, installation_id: int) -> None:
        """Its repositories and their results go with it."""
        ...

    async def remove_repos(self, installation_id: int, repository_ids: Sequence[int]) -> None:
        """Their results go with them."""
        ...

    async def repo(self, repository_id: int) -> RepoAccess | None: ...

    async def rename_repo(self, repository_id: int, full_name: str) -> None: ...

    async def uploads_since(self, repository_id: int, since: datetime) -> int: ...

    async def save_result(self, result: GateResult) -> bool:
        """Store it; False if this repository already has this decision (a retried upload)."""
        ...


class WebStore(AccountStore, RepoStore, Protocol):
    """The whole website database, as the routes see it."""


OpenStore = Callable[[], AbstractAsyncContextManager[WebStore]]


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

    # --- repositories and results (phase 3) ---------------------------------------------------

    @asynccontextmanager
    async def _atomic(self) -> AsyncIterator[None]:
        async with self.conn.transaction():
            yield

    def atomic(self) -> AbstractAsyncContextManager[None]:
        return self._atomic()

    async def first_delivery(self, delivery_id: str) -> bool:
        # A month of ids is plenty to catch a replay; older ones are cleared as new ones come.
        await self.conn.execute(
            "DELETE FROM webhook_deliveries WHERE received_at < now() - interval '30 days'"
        )
        cur = await self.conn.execute(
            "INSERT INTO webhook_deliveries (delivery_id) VALUES (%s) "
            "ON CONFLICT DO NOTHING RETURNING delivery_id",
            (delivery_id,),
        )
        return await cur.fetchone() is not None

    async def save_installation(self, inst: Installation, repos: Sequence[Repo]) -> None:
        await self.conn.execute(
            """
            INSERT INTO installations (installation_id, account_id, account_login, account_type)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (installation_id) DO UPDATE
               SET account_id = EXCLUDED.account_id, account_login = EXCLUDED.account_login,
                   account_type = EXCLUDED.account_type, updated_at = now()
            """,
            (inst.installation_id, inst.account_id, inst.account_login, inst.account_type),
        )
        if not repos:
            return
        async with self.conn.cursor() as cur:
            await cur.executemany(
                """
                INSERT INTO repos (repository_id, installation_id, full_name, private)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (repository_id) DO UPDATE
                   SET installation_id = EXCLUDED.installation_id,
                       full_name = EXCLUDED.full_name, private = EXCLUDED.private
                """,
                [(r.repository_id, inst.installation_id, r.full_name, r.private) for r in repos],
            )

    async def set_suspended(self, installation_id: int, suspended: bool) -> None:
        await self.conn.execute(
            "UPDATE installations SET suspended = %s, updated_at = now() "
            "WHERE installation_id = %s",
            (suspended, installation_id),
        )

    async def delete_installation(self, installation_id: int) -> None:
        await self.conn.execute(
            "DELETE FROM installations WHERE installation_id = %s", (installation_id,)
        )

    async def remove_repos(self, installation_id: int, repository_ids: Sequence[int]) -> None:
        await self.conn.execute(
            "DELETE FROM repos WHERE installation_id = %s AND repository_id = ANY(%s)",
            (installation_id, list(repository_ids)),
        )

    async def repo(self, repository_id: int) -> RepoAccess | None:
        cur = await self.conn.execute(
            """
            SELECT r.repository_id, r.full_name, r.installation_id, i.suspended
              FROM repos r JOIN installations i USING (installation_id)
             WHERE r.repository_id = %s
            """,
            (repository_id,),
        )
        row = await cur.fetchone()
        return None if row is None else RepoAccess(**row)  # type: ignore[arg-type]

    async def rename_repo(self, repository_id: int, full_name: str) -> None:
        await self.conn.execute(
            "UPDATE repos SET full_name = %s WHERE repository_id = %s", (full_name, repository_id)
        )

    async def uploads_since(self, repository_id: int, since: datetime) -> int:
        cur = await self.conn.execute(
            "SELECT count(*) AS n FROM gate_results WHERE repository_id = %s AND received_at > %s",
            (repository_id, since),
        )
        row = await cur.fetchone()
        return int(row["n"]) if row else 0  # type: ignore[call-overload]

    async def save_result(self, result: GateResult) -> bool:
        cur = await self.conn.execute(
            """
            INSERT INTO gate_results (repository_id, decision_id, pr_number, head_sha, base_sha,
                                      run_url, verdict, decided_at, report, runs)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (repository_id, decision_id) DO NOTHING
            RETURNING decision_id
            """,
            (
                result.repository_id,
                result.decision_id,
                result.pr_number,
                result.head_sha,
                result.base_sha,
                result.run_url,
                result.verdict,
                result.decided_at,
                Jsonb(result.report),
                Jsonb(result.runs),
            ),
        )
        return await cur.fetchone() is not None
