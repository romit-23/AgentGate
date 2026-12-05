"""The website's accounts schema and PostgresStore on a fresh database (web/migrate.py,
web/store.py). Needs the compose Postgres (`make up`)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from agents.research_assistant.settings import Settings
from web.migrate import apply_web_migrations
from web.store import MAX_SESSIONS_PER_USER, PostgresStore, new_token, token_hash

pytestmark = pytest.mark.integration

DB = "agentgate_web_test"


@pytest.fixture
def web_url(test_settings: Settings) -> Iterator[str]:
    url = test_settings.database_url.get_secret_value()
    admin = make_conninfo(url, dbname="postgres")
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(DB)))
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DB)))
    yield make_conninfo(url, dbname=DB)
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(DB)))


def _later(**delta: float) -> datetime:
    return datetime.now(UTC) + timedelta(**delta)


async def test_migrations_apply_once(web_url: str) -> None:
    assert await apply_web_migrations(web_url) == ["0001_accounts"]
    assert await apply_web_migrations(web_url) == []


async def test_store_round_trip(web_url: str) -> None:
    await apply_web_migrations(web_url)
    token = new_token()
    async with PostgresStore.connect(web_url) as store:
        user = await store.upsert_user(4242, "octo-dev", "https://a/4242")
        await store.create_session(user.id, token_hash(token), "csrf-1", _later(days=14))
        who = await store.signed_in(token_hash(token))
        assert who is not None and who.user == user and who.csrf_token == "csrf-1"
        assert await store.signed_in(token_hash("someone-else")) is None

        # A new login updates the profile, keeps the id and creation time.
        again = await store.upsert_user(4242, "octo-renamed", None)
        assert (again.id, again.created_at) == (user.id, user.created_at)
        assert again.login == "octo-renamed"

        await store.delete_session(token_hash(token))
        assert await store.signed_in(token_hash(token)) is None


async def test_expired_sessions_are_invalid_and_cleared_at_the_next_sign_in(web_url: str) -> None:
    await apply_web_migrations(web_url)
    old, fresh = new_token(), new_token()
    async with PostgresStore.connect(web_url) as store:
        user = await store.upsert_user(1, "a", None)
        await store.create_session(user.id, token_hash(old), "c", _later(seconds=-1))
        assert await store.signed_in(token_hash(old)) is None
        await store.create_session(user.id, token_hash(fresh), "c", _later(days=1))
        cur = await store.conn.execute("SELECT count(*) AS n FROM sessions")
        row = await cur.fetchone()
        assert row is not None and row["n"] == 1


async def test_delete_user_removes_their_sessions_only(web_url: str) -> None:
    await apply_web_migrations(web_url)
    t1, t2 = new_token(), new_token()
    async with PostgresStore.connect(web_url) as store:
        u1 = await store.upsert_user(1, "one", None)
        u2 = await store.upsert_user(2, "two", None)
        await store.create_session(u1.id, token_hash(t1), "c1", _later(days=1))
        await store.create_session(u2.id, token_hash(t2), "c2", _later(days=1))
        await store.delete_user(u1.id)
        assert await store.signed_in(token_hash(t1)) is None
        who = await store.signed_in(token_hash(t2))
        assert who is not None and who.user.login == "two"


async def test_only_session_hashes_fit_the_table(web_url: str) -> None:
    await apply_web_migrations(web_url)
    async with PostgresStore.connect(web_url) as store:
        user = await store.upsert_user(1, "a", None)
        with pytest.raises(psycopg.errors.CheckViolation):
            await store.create_session(user.id, b"raw-token", "c", _later(days=1))


async def test_each_user_keeps_only_their_newest_sessions(web_url: str) -> None:
    await apply_web_migrations(web_url)
    async with PostgresStore.connect(web_url) as store:
        me = await store.upsert_user(1, "me", None)
        other = await store.upsert_user(2, "other", None)
        theirs = new_token()
        await store.create_session(other.id, token_hash(theirs), "c", _later(days=1))
        mine = [new_token() for _ in range(MAX_SESSIONS_PER_USER + 2)]
        for t in mine:
            await store.create_session(me.id, token_hash(t), "c", _later(days=1))
        alive = [t for t in mine if await store.signed_in(token_hash(t)) is not None]
        assert alive == mine[2:]
        assert await store.signed_in(token_hash(theirs)) is not None
