"""`agentgate migrate` on a fresh database, sharing schema_migrations with the agent's runner."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from agentgate.migrate import apply_gate_migrations
from agents.research_assistant.db import apply_migrations
from agents.research_assistant.settings import Settings

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
DB = "agentgate_migrate_test"


@pytest.fixture
def fresh_url(test_settings: Settings) -> Iterator[str]:
    url = test_settings.database_url.get_secret_value()
    admin = make_conninfo(url, dbname="postgres")
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(DB)))
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DB)))
    yield make_conninfo(url, dbname=DB)
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(DB)))


async def test_gate_migrations_then_the_agent_runner(fresh_url: str) -> None:
    assert await apply_gate_migrations(fresh_url) == [
        "0003_eval_runs",
        "0004_eval_run_scope",
        "0005_gate_decisions",
    ]
    assert await apply_gate_migrations(fresh_url) == []
    async with await psycopg.AsyncConnection.connect(fresh_url) as conn:
        cur = await conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
        )
        tables = [row[0] for row in await cur.fetchall()]
        assert tables == [
            "agent_versions",
            "case_results",
            "datasets",
            "eval_runs",
            "gate_decisions",
            "schema_migrations",
        ]
        # The agent's runner then applies only its own two files: the shared table records 3–5.
        applied = await apply_migrations(conn, REPO / "migrations")
    assert applied == ["0001_kb", "0002_mock_outbox"]
    assert await apply_gate_migrations(fresh_url) == []
