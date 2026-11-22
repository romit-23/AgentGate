"""Postgres access: connection pool with pgvector registered, and a plain-SQL migration runner.

Run `python -m agents.research_assistant.db` to apply pending migrations.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import psycopg
from pgvector.psycopg import register_vector_async
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from agents.research_assistant.settings import SCHEMA_EMBEDDING_DIM, Settings, get_settings

_MIGRATION_RE = re.compile(r"^(?P<version>\d{4})_[a-z0-9_]+\.sql$")
_MIGRATION_LOCK_ID = 7_420_001  # arbitrary constant for pg_advisory_lock

_CREATE_TRACKING_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
)
"""


class ConfigError(RuntimeError):
    """Settings are inconsistent with the database schema."""


def check_embedding_dim(settings: Settings) -> None:
    if settings.embedding_dim != SCHEMA_EMBEDDING_DIM:
        raise ConfigError(
            f"EMBEDDING_DIM={settings.embedding_dim} but the kb_chunks.embedding column is "
            f"vector({SCHEMA_EMBEDDING_DIM}); add a migration before changing the dimension"
        )


def _read_migrations(migrations_dir: Path) -> list[tuple[str, str]]:
    """(version, sql) for every NNNN_*.sql file, sorted. Tiny files, so sync I/O is fine."""
    files = sorted(p for p in migrations_dir.glob("*.sql") if _MIGRATION_RE.match(p.name))
    return [(p.stem, p.read_text(encoding="utf-8")) for p in files]


async def apply_migrations(conn: AsyncConnection, migrations_dir: Path) -> list[str]:
    """Apply unapplied NNNN_*.sql files in order. Returns the versions applied.

    Each file commits in its own transaction, so a failure leaves earlier files applied.
    A session advisory lock serializes concurrent runners (e.g. app replicas starting together).
    psycopg opens an implicit transaction on the first statement; we commit before every
    `conn.transaction()` block so it is a real BEGIN/COMMIT, not a savepoint.
    """
    migrations = _read_migrations(migrations_dir)
    await conn.execute("SELECT pg_advisory_lock(%s)", (_MIGRATION_LOCK_ID,))
    try:
        await conn.execute(_CREATE_TRACKING_SQL)
        async with conn.cursor() as cur:
            await cur.execute("SELECT version FROM schema_migrations")
            done = {str(row[0]) for row in await cur.fetchall()}
        await conn.commit()

        applied: list[str] = []
        for version, sql in migrations:
            if version in done:
                continue
            async with conn.transaction():
                await conn.execute(sql)
                await conn.execute(
                    "INSERT INTO schema_migrations (version) VALUES (%s)", (version,)
                )
            applied.append(version)
        return applied
    finally:
        await conn.rollback()  # clear any failed/implicit transaction before unlocking
        await conn.execute("SELECT pg_advisory_unlock(%s)", (_MIGRATION_LOCK_ID,))
        await conn.commit()


async def migrate(settings: Settings) -> list[str]:
    url = settings.database_url.get_secret_value()
    async with await psycopg.AsyncConnection.connect(url) as conn:
        return await apply_migrations(conn, Path(settings.migrations_dir))


async def create_pool(
    database_url: str, min_size: int = 1, max_size: int = 5
) -> AsyncConnectionPool:
    """Open a pool whose connections have the pgvector type registered.

    The `vector` extension must already exist (run migrations first).
    """
    pool = AsyncConnectionPool(
        database_url,
        min_size=min_size,
        max_size=max_size,
        open=False,
        configure=register_vector_async,
    )
    try:
        await pool.open(wait=True, timeout=10)
    except BaseException:
        await pool.close()
        raise
    return pool


def main() -> None:
    applied = asyncio.run(migrate(get_settings()))
    print(f"applied migrations: {', '.join(applied) if applied else 'none (up to date)'}")


if __name__ == "__main__":
    main()
