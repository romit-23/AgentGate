"""Public deployment mode: dashboard-only app on the read-only role (deploy/readonly-role.sql)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import psycopg
import pytest
from psycopg import AsyncConnection, errors
from psycopg.conninfo import make_conninfo
from pydantic import SecretStr

from agents.research_assistant.settings import Settings
from app.main import create_app
from app.settings import AppSettings

pytestmark = pytest.mark.integration

ROLE_SQL = Path(__file__).resolve().parents[2] / "deploy" / "readonly-role.sql"
ROLE = "agentgate_dashboard"
TEST_PASSWORD = "dashboard-test-only"  # throwaway test database


@pytest.fixture
async def readonly_url(conn: AsyncConnection, test_settings: Settings) -> AsyncIterator[str]:
    """The role created by the shipped SQL (run twice: it must be re-runnable)."""
    await conn.execute(ROLE_SQL.read_text(encoding="utf-8"))
    await conn.execute(ROLE_SQL.read_text(encoding="utf-8"))
    await conn.execute(f"ALTER ROLE {ROLE} PASSWORD '{TEST_PASSWORD}'")
    await conn.commit()
    yield make_conninfo(
        test_settings.database_url.get_secret_value(), user=ROLE, password=TEST_PASSWORD
    )


async def test_readonly_role_reads_but_cannot_write(readonly_url: str) -> None:
    async with await psycopg.AsyncConnection.connect(readonly_url, autocommit=True) as ro:
        for table in ("agent_versions", "datasets", "eval_runs", "case_results", "gate_decisions"):
            await ro.execute(f"SELECT count(*) FROM {table}")  # noqa: S608 - fixed names
        with pytest.raises(errors.ReadOnlySqlTransaction):
            await ro.execute("DELETE FROM gate_decisions")
        # Even with read-only switched off for the session, there is no write grant.
        await ro.execute("SET default_transaction_read_only = off")
        with pytest.raises(errors.InsufficientPrivilege):
            await ro.execute("DELETE FROM gate_decisions")
        for table in ("kb_chunks", "checkpoints", "mock_outbox", "schema_migrations"):
            with pytest.raises(errors.InsufficientPrivilege):
                await ro.execute(f"SELECT 1 FROM {table} LIMIT 1")  # noqa: S608


async def test_dashboard_only_app_on_the_readonly_role(
    readonly_url: str, test_settings: Settings
) -> None:
    settings = test_settings.model_copy(
        update={
            "database_url": SecretStr(readonly_url),
            "openai_api_key": None,
            "gemini_api_key": None,
            "anthropic_api_key": None,
            "agentgate_api_key": None,
        }
    )
    app = create_app(settings=settings)
    app.state.app_settings = AppSettings(
        _env_file=None, agentgate_serve_agent=False, agentgate_admin_key=SecretStr("set-anyway")
    )
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            assert (await client.get("/livez")).status_code == 200
            assert (await client.get("/health")).json() == {"status": "ok", "db": "ok"}
            assert (await client.get("/api/versions")).status_code == 200
            assert (await client.get("/")).status_code == 200
            chat = await client.post("/v1/chat", json={"message": "hi"})
            assert chat.status_code == 503
            # Even with an admin key configured, a dashboard-only server starts no runs.
            run = await client.post("/api/runs", json={}, headers={"X-Admin-Key": "set-anyway"})
            assert run.status_code == 503
    assert not hasattr(app.state, "runner")
