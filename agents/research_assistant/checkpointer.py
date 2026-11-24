"""LangGraph Postgres checkpointer: conversation state per session (thread_id = session_id).

It needs its own pool: the saver requires autocommit, dict rows and no prepared statements,
unlike the app pool. It also owns its tables (`checkpoint*`), created by `setup()`; they are not
in migrations/ (see docs/decisions/0001-plain-sql-migrations.md).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

POOL_OPEN_TIMEOUT_S = 10.0


@asynccontextmanager
async def open_checkpointer(
    database_url: str, min_size: int = 1, max_size: int = 5
) -> AsyncIterator[AsyncPostgresSaver]:
    pool: AsyncConnectionPool[AsyncConnection[DictRow]] = AsyncConnectionPool(
        database_url,
        min_size=min_size,
        max_size=max_size,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )
    try:
        await pool.open(wait=True, timeout=POOL_OPEN_TIMEOUT_S)
        saver = AsyncPostgresSaver(pool)
        await saver.setup()  # idempotent
        yield saver
    finally:
        await pool.close()
