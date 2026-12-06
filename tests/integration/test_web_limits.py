"""Rate-limit counters on Postgres (`PostgresStore.hit`, web/sql/0005): fixed windows that
count across connections, as separate serverless invocations would, and expire. Needs the
compose Postgres (`make up`)."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import psycopg
import pytest

from web.limits import SIGN_IN, Limiter
from web.migrate import apply_web_migrations
from web.store import PostgresStore

pytestmark = pytest.mark.integration


def test_counts_are_shared_across_connections_and_old_windows_go(web_url: str) -> None:
    limiter = Limiter(b"postgresql://test")
    key = limiter.key("address:198.51.100.7")

    async def run() -> list[tuple[int, int]]:
        await apply_web_migrations(web_url)
        seen = []
        for _ in range(3):  # a new connection each time, like separate invocations
            async with PostgresStore.connect(web_url) as store:
                seen.append(await store.hit("sign-in", key, 600))
        async with PostgresStore.connect(web_url) as store:
            seen.append(await store.hit("sign-in", limiter.key("address:other"), 600))
            seen.append(await store.hit("upload-repo", key, 600))
            # The limit itself: room until the count passes it.
            await store.conn.execute(
                "UPDATE rate_limits SET hits = %s WHERE bucket = 'sign-in' AND key = %s",
                (SIGN_IN.per_window - 1, key),
            )
            assert await limiter.check(store, (SIGN_IN, key)) is None
            wait = await limiter.check(store, (SIGN_IN, key))
            assert wait is not None and 1 <= wait <= SIGN_IN.window_s
            # Windows older than a day are pruned by a later hit.
            await store.conn.execute(
                "INSERT INTO rate_limits VALUES ('sign-in', %s, now() - interval '2 days', 5)",
                (key,),
            )
            with patch("web.store.secrets.randbelow", return_value=0):
                await store.hit("sign-in", key, 600)
        return seen

    seen = asyncio.run(run())
    assert [hits for hits, _ in seen] == [1, 2, 3, 1, 1]
    assert all(1 <= left <= 600 for _, left in seen)
    with psycopg.connect(web_url) as conn:
        rows = conn.execute("SELECT key FROM rate_limits").fetchall()
        old = conn.execute(
            "SELECT count(*) FROM rate_limits WHERE window_start < now() - interval '1 day'"
        ).fetchone()
    assert old == (0,)
    assert all(len(bytes(k)) == 16 and b"198.51" not in bytes(k) for (k,) in rows)
