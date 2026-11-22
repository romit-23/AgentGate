from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import psycopg
import pytest
from psycopg import AsyncConnection

from agents.research_assistant.db import apply_migrations
from agents.research_assistant.settings import Settings

pytestmark = pytest.mark.integration


async def _other_conn(settings: Settings) -> AsyncConnection:
    return await psycopg.AsyncConnection.connect(settings.database_url.get_secret_value())


async def test_migrations_idempotent(conn: AsyncConnection, test_settings: Settings) -> None:
    # The `conn` fixture already applied everything; a second run must be a no-op.
    assert await apply_migrations(conn, Path(test_settings.migrations_dir)) == []


async def test_applied_schema_visible_from_another_connection(
    conn: AsyncConnection, test_settings: Settings
) -> None:
    """Catches the implicit-transaction bug: migrations must be committed, not left pending."""
    async with await _other_conn(test_settings) as other, other.cursor() as cur:
        await cur.execute(
            "SELECT indexname FROM pg_indexes WHERE tablename = 'kb_chunks' ORDER BY indexname"
        )
        indexes = {row[0] for row in await cur.fetchall()}
        await cur.execute("SELECT version FROM schema_migrations")
        versions = {row[0] for row in await cur.fetchall()}
    assert {"kb_chunks_embedding_hnsw", "kb_chunks_tsv_gin"} <= indexes
    assert "0001_kb" in versions
    assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


@pytest.fixture
async def scratch_migrations(tmp_path: Path, test_settings: Settings) -> AsyncIterator[Path]:
    (tmp_path / "9001_review_ok.sql").write_text("CREATE TABLE review_ok (id int);")
    (tmp_path / "9002_review_fail.sql").write_text("SELECT 1/0;")
    yield tmp_path
    async with await _other_conn(test_settings) as other:
        await other.execute("DROP TABLE IF EXISTS review_ok")
        await other.execute("DELETE FROM schema_migrations WHERE version LIKE '900%%'")
        await other.commit()


async def test_failed_migration_keeps_earlier_ones_committed(
    conn: AsyncConnection, test_settings: Settings, scratch_migrations: Path
) -> None:
    with pytest.raises(psycopg.errors.DivisionByZero):
        await apply_migrations(conn, scratch_migrations)

    async with await _other_conn(test_settings) as other, other.cursor() as cur:
        await cur.execute("SELECT to_regclass('review_ok') IS NOT NULL")
        row = await cur.fetchone()
        assert row is not None and row[0] is True
        await cur.execute("SELECT version FROM schema_migrations WHERE version LIKE '900%%'")
        assert [r[0] for r in await cur.fetchall()] == ["9001_review_ok"]

    # The connection is usable afterwards and the advisory lock was released.
    async with await _other_conn(test_settings) as other, other.cursor() as cur:
        await cur.execute("SELECT pg_try_advisory_lock(7420001)")
        row = await cur.fetchone()
        assert row is not None and row[0] is True
