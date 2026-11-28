"""Agent against the real compose Postgres: checkpointer persistence, outbox, real retrieval.

The LLM is still scripted (no network); the KB uses the deterministic HashingEmbedder.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from langfuse import Langfuse
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool
from pydantic import SecretStr

from agents.research_assistant.checkpointer import open_checkpointer
from agents.research_assistant.db import create_pool
from agents.research_assistant.graph import GraphLimits, build_graph
from agents.research_assistant.kb.documents import KBDocument
from agents.research_assistant.kb.embeddings import HashingEmbedder
from agents.research_assistant.kb.ingest import ingest
from agents.research_assistant.runner import AgentRunner
from agents.research_assistant.settings import Settings
from agents.research_assistant.tools.email import EmailDraft, PostgresOutbox
from agents.research_assistant.tools.registry import ToolDeps
from app.main import create_app
from tests.unit.agent_harness import TEST_VERSION
from tests.unit.fakes import ScriptedChatModel, assistant, tool_call

pytestmark = pytest.mark.integration

EMAIL = {"to": "ana@example.com", "subject": "Quote", "body": "Pro plan quote"}


@pytest.fixture
async def kb(
    empty_kb: AsyncConnection, corpus: list[KBDocument], embedder: HashingEmbedder
) -> AsyncConnection:
    await ingest(empty_kb, corpus, embedder)
    return empty_kb


@pytest.fixture
async def pool(test_settings: Settings, kb: AsyncConnection) -> AsyncIterator[AsyncConnectionPool]:
    p = await create_pool(test_settings.database_url.get_secret_value())
    try:
        yield p
    finally:
        await p.close()


def _runner(
    model: ScriptedChatModel, pool: AsyncConnectionPool, checkpointer: object
) -> AgentRunner:
    lf = Langfuse(tracing_enabled=False)
    graph = build_graph(
        model=model,
        deps=ToolDeps(pool=pool, embedder=HashingEmbedder(dim=768), outbox=PostgresOutbox(pool)),
        langfuse=lf,
        system_prompt="test",
        limits=GraphLimits(max_steps=8, max_tokens=20_000),
        checkpointer=checkpointer,  # type: ignore[arg-type]
    )
    return AgentRunner(graph=graph, version=TEST_VERSION, langfuse=lf, timeout_s=30, max_steps=8)


async def _outbox_rows(conn: AsyncConnection, session_id: str) -> int:
    async with conn.cursor() as cur:
        await cur.execute("SELECT count(*) FROM mock_outbox WHERE session_id = %s", (session_id,))
        row = await cur.fetchone()
    await conn.commit()
    return int(row[0]) if row else 0


async def test_pause_survives_a_new_checkpointer_and_outbox_records_once(
    test_settings: Settings, pool: AsyncConnectionPool, conn: AsyncConnection
) -> None:
    url = test_settings.database_url.get_secret_value()
    session = f"it-{uuid.uuid4().hex}"
    script = [assistant(None, tool_call("send_email", EMAIL, "e1")), assistant("Sent.")]

    async with open_checkpointer(url) as saver:
        paused = await _runner(ScriptedChatModel(script), pool, saver).chat(
            session, "email it to ana@example.com"
        )
    assert paused.status == "awaiting_approval"
    assert await _outbox_rows(conn, session) == 0

    # A brand-new checkpointer + graph (as after an app restart) resumes the same session.
    async with open_checkpointer(url) as saver:
        runner = _runner(ScriptedChatModel(script[1:]), pool, saver)
        assert await runner.pending(session) is not None
        done = await runner.approve(session, approved=True)
    assert done.status == "completed"
    assert done.trajectory.final_answer == "Sent."
    assert await _outbox_rows(conn, session) == 1


async def test_search_kb_hits_real_retrieval(
    test_settings: Settings, pool: AsyncConnectionPool
) -> None:
    model = ScriptedChatModel(
        [
            assistant(
                None,
                tool_call("search_kb", {"query": "How much does the Pro plan cost per seat?"}),
            ),
            assistant("answer"),
        ]
    )
    async with open_checkpointer(test_settings.database_url.get_secret_value()) as saver:
        out = await _runner(model, pool, saver).chat(f"it-{uuid.uuid4().hex}", "pro price?")
    assert out.status == "completed"
    ids = out.trajectory.retrieved_doc_ids
    assert any(d.startswith("pricing-") for d in ids), ids
    tool_msg = model.calls[1][-1]
    assert tool_msg["role"] == "tool"
    assert '<doc id="pricing-' in tool_msg["content"]


async def test_full_app_chat_and_approve(
    test_settings: Settings, kb: AsyncConnection, conn: AsyncConnection
) -> None:
    settings = test_settings.model_copy(update={"agentgate_api_key": SecretStr("it-key")})
    model = ScriptedChatModel(
        [assistant(None, tool_call("send_email", EMAIL, "e1")), assistant("Sent.")]
    )
    app = create_app(settings=settings, chat_model=model)
    session = f"it-{uuid.uuid4().hex}"
    headers = {"X-API-Key": "it-key"}
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            paused = await client.post(
                "/v1/chat",
                json={"session_id": session, "message": "email it to ana@example.com"},
                headers=headers,
            )
            done = await client.post(
                f"/v1/chat/{session}/approve", json={"approved": True}, headers=headers
            )
    assert paused.status_code == 200
    assert paused.json()["status"] == "awaiting_approval"
    assert done.status_code == 200
    assert done.json()["status"] == "completed"
    assert done.json()["version_id"] == app.state.runner.version.version_id
    assert await _outbox_rows(conn, session) == 1


async def test_postgres_outbox_record_is_idempotent(
    pool: AsyncConnectionPool, conn: AsyncConnection
) -> None:
    session = f"it-{uuid.uuid4().hex}"
    outbox = PostgresOutbox(pool)
    draft = EmailDraft.model_validate(EMAIL)
    assert await outbox.record(session, "e1", draft) is True
    assert await outbox.record(session, "e1", draft) is False
    assert await outbox.record(session, "e2", draft) is True
    assert await _outbox_rows(conn, session) == 2
