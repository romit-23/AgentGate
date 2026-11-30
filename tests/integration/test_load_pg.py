"""The load test against the real API app, checkpointer and Postgres, with a scripted model.

Proves the isolation check end to end at the PRD's 50 sessions / 25 concurrent, for free, and that
the checkpoint scan finds a planted leak.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx
import psycopg
import pytest
from psycopg import AsyncConnection
from pydantic import SecretStr

from agentgate.config import ConfigError
from agentgate.load.canary import CanarySet
from agentgate.load.checkpoints import check_tables, scan
from agentgate.load.report import build_report
from agentgate.load.runner import run_load
from agents.research_assistant.llm import LLMResult
from agents.research_assistant.settings import Settings
from app.main import create_app

pytestmark = pytest.mark.integration

KEY = "integration-key"


class EchoModel:
    """Answers with every user message it was given: whatever reached its context is visible."""

    async def complete(
        self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]]
    ) -> LLMResult:
        await asyncio.sleep(0.005)  # let sessions interleave
        seen = " | ".join(str(m["content"]) for m in messages if m["role"] == "user")
        return LLMResult(
            message={"role": "assistant", "content": seen},
            tokens_in=1,
            tokens_out=1,
            cost_usd=0.0,
            model="echo",
        )


@pytest.fixture
def dsn(test_settings: Settings) -> str:
    return test_settings.database_url.get_secret_value()


@pytest.fixture
async def client(
    test_settings: Settings, conn: AsyncConnection
) -> AsyncIterator[httpx.AsyncClient]:
    settings = test_settings.model_copy(
        update={"agentgate_api_key": SecretStr(KEY), "rate_limit_per_minute": 600}
    )
    app = create_app(settings=settings, chat_model=EchoModel())
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"X-API-Key": KEY},
            timeout=60,
        ) as c,
    ):
        yield c


async def test_fifty_sessions_never_see_each_other(client: httpx.AsyncClient, dsn: str) -> None:
    await check_tables(dsn)
    canaries = CanarySet.create(50)
    run = await run_load(client, canaries, concurrency=25, max_usd=1)
    result = await scan(dsn, canaries)
    report = build_report(
        canaries, run, result, concurrency=25, target="t", git_sha="s", started_at="now"
    )
    assert report.reasons == []
    assert report.verdict == "pass"
    assert (report.requests, report.recalled, report.errors) == (100, 50, {})
    assert (result.threads, result.own_found) == (50, 50)


async def test_a_canary_in_the_wrong_thread_is_found(client: httpx.AsyncClient, dsn: str) -> None:
    canaries = CanarySet.create(4)
    await run_load(client, canaries, concurrency=4, max_usd=1)
    a, b, *_ = canaries.sessions
    async with await psycopg.AsyncConnection.connect(dsn) as conn:
        for thread in (a.session_id, "someone-elses-thread"):
            # Binary around the canary, as in a real msgpack value.
            blob = b"\x92\x00\xff" + b.canary.encode() + b"\x80\xfe"
            await conn.execute(
                "INSERT INTO checkpoint_blobs"
                " (thread_id, checkpoint_ns, channel, version, type, blob)"
                " VALUES (%s, '', 'planted', '1', 'msgpack', %s)",
                (thread, blob),
            )
    try:
        result = await scan(dsn, canaries)
    finally:
        async with await psycopg.AsyncConnection.connect(dsn) as conn:
            await conn.execute("DELETE FROM checkpoint_blobs WHERE channel = 'planted'")
    assert result.leaks == {a.session_id: {b.session_id}}
    assert result.foreign_threads == ("someone-elses-thread",)
    assert result.own_found == 4


async def test_an_unreachable_database_fails_before_anything_is_sent() -> None:
    with pytest.raises(ConfigError, match="cannot reach") as err:
        await check_tables("postgresql://u:hunter2@127.0.0.1:1/x")
    assert "hunter2" not in str(err.value)
