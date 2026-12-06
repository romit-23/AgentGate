"""The website's database: users and sessions (`AccountStore`, phase 2), repositories and
their uploaded gate results (`RepoStore`, phase 3), and what a signed-in user may see of them
(`DashboardStore`, phase 4), and rate-limit counters (`RateLimitStore`, phase 5).
`PostgresStore` implements all four.

Isolation (phase 4): every `DashboardStore` read takes the session's hash and joins the
repositories GitHub listed for that session at sign-in (`session_repos`), on the repository and
its installation, while `sessions.access_until` hasn't passed. There's no read of a repository's
results that skips that join, so a route can't forget the check.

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
from datetime import datetime, timedelta
from typing import Any, Literal, Protocol
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from web.github import Grant

# A user signed in on more devices than this loses the oldest sessions first. It bounds the
# rows one GitHub account can create by signing in over and over.
MAX_SESSIONS_PER_USER = 10

# How long the repository list GitHub gives at sign-in is trusted. After that the dashboard
# shows nothing until the user signs in again (the website keeps no GitHub token to re-ask).
ACCESS_TTL = timedelta(hours=24)

# Old rate-limit windows are deleted by about one request in this many.
PRUNE_ONE_IN = 100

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
    """The user behind a valid session, that session's CSRF token, and until when the
    repository list GitHub gave at sign-in is trusted (None: GitHub didn't give one)."""

    user: User
    csrf_token: str
    access_until: datetime | None = None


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
UploadOutcome = Literal["stored", "duplicate", "rate_limited", "full", "too_large", "invalid"]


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

    async def record_upload(self, repository_id: int, outcome: UploadOutcome) -> None:
        """Note an upload attempt with a valid token, for the setup checklist."""
        ...


# --- what a signed-in user sees (phase 4) ---------------------------------------------------


@dataclass(frozen=True)
class RepoCard:
    """A repository the session may see, with a summary of its results."""

    repository_id: int
    full_name: str
    private: bool
    suspended: bool
    results: int
    latest_verdict: str | None
    latest_at: datetime | None
    last_upload_at: datetime | None
    last_upload_outcome: str | None


@dataclass(frozen=True)
class HistoryRow:
    """One decision in a repository's history: enough for the table and the trend charts."""

    decision_id: UUID
    pr_number: int
    head_sha: str
    verdict: str
    decided_at: datetime
    metrics: list[dict[str, Any]]  # the report's verdict.metrics, as uploaded
    candidate_cost_usd: float | None


@dataclass(frozen=True)
class StoredDecision:
    """One decision with its whole report, and the compared runs without their case rows."""

    decision_id: UUID
    pr_number: int
    head_sha: str
    base_sha: str | None
    verdict: str
    decided_at: datetime
    received_at: datetime
    run_id: str | None  # the workflow run, from the upload's OIDC token
    report: dict[str, Any]
    runs: list[dict[str, Any]]


class DashboardStore(Protocol):
    async def save_access(self, id_hash: bytes, grants: Sequence[Grant] | None) -> None:
        """Replace the session's repository list. `grants=None` (GitHub didn't answer) leaves
        it empty and marks it as never checked."""
        ...

    async def visible_repos(self, id_hash: bytes) -> list[RepoCard]: ...

    async def visible_repo(self, id_hash: bytes, full_name: str) -> RepoCard | None:
        """The repository by name (case-insensitive), or None when it doesn't exist or this
        session may not see it: the two look the same."""
        ...

    async def history(
        self, id_hash: bytes, repository_id: int, limit: int, offset: int
    ) -> list[HistoryRow]:
        """Newest first. Empty when the session may not see the repository."""
        ...

    async def decision(
        self, id_hash: bytes, repository_id: int, decision_id: UUID
    ) -> StoredDecision | None: ...


class RateLimitStore(Protocol):
    async def hit(self, bucket: str, key: bytes, window_s: int) -> tuple[int, int]:
        """Count one request for `key` in the current fixed window of `window_s` seconds.
        Returns the window's count so far, this one included, and the seconds until it ends."""
        ...


class WebStore(AccountStore, RepoStore, DashboardStore, RateLimitStore, Protocol):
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
            SELECT u.id, u.github_id, u.login, u.avatar_url, u.created_at, s.csrf_token,
                   s.access_until
              FROM sessions s JOIN users u ON u.id = s.user_id
             WHERE s.id_hash = %s AND s.expires_at > now()
            """,
            (id_hash,),
        )
        row = await cur.fetchone()
        if row is None:
            return None
        csrf = str(row.pop("csrf_token"))
        until = row.pop("access_until")
        return SignedIn(User(**row), csrf, until)  # type: ignore[arg-type]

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

    async def record_upload(self, repository_id: int, outcome: UploadOutcome) -> None:
        await self.conn.execute(
            "UPDATE repos SET last_upload_at = now(), last_upload_outcome = %s "
            "WHERE repository_id = %s",
            (outcome, repository_id),
        )

    # --- rate limits (phase 5) ---------------------------------------------------------------

    async def hit(self, bucket: str, key: bytes, window_s: int) -> tuple[int, int]:
        cur = await self.conn.execute(
            """
            INSERT INTO rate_limits AS rl (bucket, key, window_start, hits)
            VALUES (%(b)s, %(k)s,
                    to_timestamp(floor(extract(epoch FROM now()) / %(w)s) * %(w)s), 1)
            ON CONFLICT (bucket, key, window_start) DO UPDATE SET hits = rl.hits + 1
            RETURNING hits,
                      ceil(extract(epoch FROM rl.window_start
                                   + make_interval(secs => %(w)s) - now()))::int AS left_s
            """,
            {"b": bucket, "k": key, "w": window_s},
        )
        row = await cur.fetchone()
        if secrets.randbelow(PRUNE_ONE_IN) == 0:
            await self.conn.execute(
                "DELETE FROM rate_limits WHERE window_start < now() - interval '1 day'"
            )
        hits, left_s = (row or {}).get("hits"), (row or {}).get("left_s")
        if not (isinstance(hits, int) and isinstance(left_s, int)):  # RETURNING gives both
            raise RuntimeError("rate limit upsert returned no count")
        return hits, max(1, left_s)

    # --- what a signed-in user sees (phase 4) -----------------------------------------------

    async def save_access(self, id_hash: bytes, grants: Sequence[Grant] | None) -> None:
        async with self.conn.transaction():
            await self.conn.execute("DELETE FROM session_repos WHERE id_hash = %s", (id_hash,))
            await self.conn.execute(
                "UPDATE sessions SET access_until = "
                "CASE WHEN %s THEN now() + make_interval(secs => %s) END WHERE id_hash = %s",
                (grants is not None, ACCESS_TTL.total_seconds(), id_hash),
            )
            if grants:
                async with self.conn.cursor() as c:
                    await c.executemany(
                        "INSERT INTO session_repos (id_hash, repository_id, installation_id) "
                        "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                        [(id_hash, g.repository_id, g.installation_id) for g in grants],
                    )

    async def _cards(self, id_hash: bytes, where: str, args: tuple[object, ...]) -> list[RepoCard]:
        cur = await self.conn.execute(
            f"""
            SELECT r.repository_id, r.full_name, r.private, i.suspended,
                   r.last_upload_at, r.last_upload_outcome,
                   (SELECT count(*) FROM gate_results g
                     WHERE g.repository_id = r.repository_id) AS results,
                   latest.verdict AS latest_verdict, latest.decided_at AS latest_at
              {_VISIBLE}
              LEFT JOIN LATERAL (
                   SELECT g.verdict, g.decided_at FROM gate_results g
                    WHERE g.repository_id = r.repository_id
                    ORDER BY g.decided_at DESC, g.decision_id LIMIT 1) latest ON true
             WHERE s.id_hash = %s {where}
             ORDER BY latest.decided_at DESC NULLS LAST, lower(r.full_name), r.created_at DESC
            """,  # noqa: S608 (only fixed SQL fragments are formatted in)
            (id_hash, *args),
        )
        return [RepoCard(**row) for row in await cur.fetchall()]  # type: ignore[arg-type]

    async def visible_repos(self, id_hash: bytes) -> list[RepoCard]:
        return await self._cards(id_hash, "", ())

    async def visible_repo(self, id_hash: bytes, full_name: str) -> RepoCard | None:
        cards = await self._cards(id_hash, "AND lower(r.full_name) = lower(%s)", (full_name,))
        return cards[0] if cards else None

    async def history(
        self, id_hash: bytes, repository_id: int, limit: int, offset: int
    ) -> list[HistoryRow]:
        cur = await self.conn.execute(
            f"""
            SELECT g.decision_id, g.pr_number, g.head_sha, g.verdict, g.decided_at,
                   COALESCE(g.report #> '{{verdict,metrics}}', '[]'::jsonb) AS metrics,
                   (g.report #>> '{{candidate,cost_usd}}')::float8 AS candidate_cost_usd
              {_VISIBLE}
              JOIN gate_results g ON g.repository_id = r.repository_id
             WHERE s.id_hash = %s AND r.repository_id = %s
             ORDER BY g.decided_at DESC, g.decision_id
             LIMIT %s OFFSET %s
            """,  # noqa: S608 (a fixed SQL fragment)
            (id_hash, repository_id, limit, offset),
        )
        return [HistoryRow(**row) for row in await cur.fetchall()]  # type: ignore[arg-type]

    async def decision(
        self, id_hash: bytes, repository_id: int, decision_id: UUID
    ) -> StoredDecision | None:
        # The runs without their case rows: the page shows each run's header only.
        cur = await self.conn.execute(
            f"""
            SELECT g.decision_id, g.pr_number, g.head_sha, g.base_sha, g.verdict, g.decided_at,
                   g.received_at, g.run_id, g.report,
                   jsonb_path_query_array(g.runs, '$[*].run') AS runs
              {_VISIBLE}
              JOIN gate_results g ON g.repository_id = r.repository_id
             WHERE s.id_hash = %s AND r.repository_id = %s AND g.decision_id = %s
            """,  # noqa: S608 (a fixed SQL fragment)
            (id_hash, repository_id, decision_id),
        )
        row = await cur.fetchone()
        return None if row is None else StoredDecision(**row)  # type: ignore[arg-type]


# The repositories a session may see: listed for it at sign-in, on the same installation as
# now, while the session and its list are both current (`access_until` NULL never passes).
# Every dashboard read starts here.
_VISIBLE = """
              FROM sessions s
              JOIN session_repos sr ON sr.id_hash = s.id_hash
                                   AND s.expires_at > now() AND s.access_until > now()
              JOIN repos r ON r.repository_id = sr.repository_id
                          AND r.installation_id = sr.installation_id
              JOIN installations i ON i.installation_id = r.installation_id
"""
