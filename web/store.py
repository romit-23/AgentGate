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
from typing import Any, Literal, Protocol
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
    event_name: str | None = None  # from the upload's OIDC token
    run_id: str | None = None  # from the upload's OIDC token


@dataclass(frozen=True)
class UploadLimits:
    """What one repository may store (security review, 2026-12-06). Anyone can install the App
    on a repository of their own and upload, so these keep one repository from filling the free
    database for everyone."""

    per_hour: int = 60
    per_day: int = 200
    kept_per_repo: int = 200  # the newest; older results are deleted as new ones arrive
    max_table_bytes: int = 300 * 1024 * 1024  # all repositories together (Neon free: 0.5 GB)

    def __post_init__(self) -> None:
        # Pruning deletes the rows the rate limits count, so it must never reach a day's worth.
        if not (self.kept_per_repo >= self.per_day >= self.per_hour > 0):
            raise ValueError("UploadLimits needs kept_per_repo >= per_day >= per_hour > 0")


SaveOutcome = Literal["stored", "duplicate", "rate_limited", "full"]


class RepoStore(Protocol):
    def atomic(self) -> AbstractAsyncContextManager[None]:
        """Everything inside commits together or not at all."""
        ...

    async def first_delivery(self, delivery_id: str) -> bool:
        """Record a webhook delivery; False if it was seen before (a replay)."""
        ...

    async def save_installation(self, inst: Installation, repos: Sequence[Repo]) -> None:
        """Create or update the installation, and add (or move to it) these repositories.
        Nothing happens for an installation that was deleted: that delivery is stale."""
        ...

    async def set_suspended(self, inst: Installation, suspended: bool) -> None:
        """Creates the installation if its `created` delivery hasn't arrived yet."""
        ...

    async def delete_installation(self, installation_id: int) -> None:
        """Its repositories and their results go with it, and the id is remembered as deleted."""
        ...

    async def remove_repos(self, installation_id: int, repository_ids: Sequence[int]) -> None:
        """Their results go with them."""
        ...

    async def repo(self, repository_id: int) -> RepoAccess | None: ...

    async def rename_repo(self, repository_id: int, full_name: str) -> None: ...

    async def save_result(self, result: GateResult, limits: UploadLimits) -> SaveOutcome:
        """Store it within `limits`, atomically per repository: "duplicate" for a decision it
        already has (a retried upload), "rate_limited" or "full" when it may not, and the
        repository's oldest results beyond `limits.kept_per_repo` are deleted."""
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
        cur = await self.conn.execute(
            """
            INSERT INTO installations (installation_id, account_id, account_login, account_type)
            SELECT %s, %s, %s, %s
             WHERE NOT EXISTS (SELECT 1 FROM deleted_installations WHERE installation_id = %s)
            ON CONFLICT (installation_id) DO UPDATE
               SET account_id = EXCLUDED.account_id, account_login = EXCLUDED.account_login,
                   account_type = EXCLUDED.account_type, updated_at = now()
            RETURNING installation_id
            """,
            (
                inst.installation_id,
                inst.account_id,
                inst.account_login,
                inst.account_type,
                inst.installation_id,
            ),
        )
        if await cur.fetchone() is None or not repos:  # deleted earlier: a stale delivery
            return
        async with self.conn.cursor() as c:
            await c.executemany(
                """
                INSERT INTO repos (repository_id, installation_id, full_name, private)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (repository_id) DO UPDATE
                   SET installation_id = EXCLUDED.installation_id,
                       full_name = EXCLUDED.full_name, private = EXCLUDED.private
                """,
                [(r.repository_id, inst.installation_id, r.full_name, r.private) for r in repos],
            )

    async def set_suspended(self, inst: Installation, suspended: bool) -> None:
        await self.save_installation(inst, [])
        await self.conn.execute(
            "UPDATE installations SET suspended = %s, updated_at = now() "
            "WHERE installation_id = %s",
            (suspended, inst.installation_id),
        )

    async def delete_installation(self, installation_id: int) -> None:
        await self.conn.execute(
            "INSERT INTO deleted_installations (installation_id) VALUES (%s) "
            "ON CONFLICT DO NOTHING",
            (installation_id,),
        )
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

    async def save_result(self, result: GateResult, limits: UploadLimits) -> SaveOutcome:
        rid = result.repository_id
        async with self.conn.transaction():
            # One upload at a time per repository, so the limits can't be raced.
            await self.conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended('gate_results:' || %s, 0))",
                (rid,),
            )
            cur = await self.conn.execute(
                "SELECT 1 FROM gate_results WHERE repository_id = %s AND decision_id = %s",
                (rid, result.decision_id),
            )
            if await cur.fetchone() is not None:
                return "duplicate"
            cur = await self.conn.execute(
                """
                SELECT count(*) FILTER (WHERE received_at > now() - interval '1 hour') AS hour,
                       count(*) FILTER (WHERE received_at > now() - interval '1 day') AS day,
                       pg_total_relation_size('gate_results') AS bytes
                  FROM gate_results WHERE repository_id = %s
                """,
                (rid,),
            )
            row = await cur.fetchone()
            if row is None:
                raise RuntimeError("an aggregate returned no row")
            if int(row["hour"]) >= limits.per_hour or int(row["day"]) >= limits.per_day:  # type: ignore[call-overload]
                return "rate_limited"
            if int(row["bytes"]) >= limits.max_table_bytes:  # type: ignore[call-overload]
                return "full"
            await self.conn.execute(
                """
                INSERT INTO gate_results (repository_id, decision_id, pr_number, head_sha,
                                          base_sha, run_url, verdict, decided_at, report, runs,
                                          event_name, run_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    rid,
                    result.decision_id,
                    result.pr_number,
                    result.head_sha,
                    result.base_sha,
                    result.run_url,
                    result.verdict,
                    result.decided_at,
                    Jsonb(result.report),
                    Jsonb(result.runs),
                    result.event_name,
                    result.run_id,
                ),
            )
            await self.conn.execute(
                """
                DELETE FROM gate_results
                 WHERE repository_id = %s
                   AND decision_id NOT IN (
                       SELECT decision_id FROM gate_results WHERE repository_id = %s
                        ORDER BY received_at DESC, decision_id LIMIT %s)
                """,
                (rid, rid, limits.kept_per_repo),
            )
        return "stored"
