"""/v1/chat routes over a scripted runner (no network, no DB)."""

from __future__ import annotations

import logging
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

from agents.research_assistant.kb.search import SearchHit
from agents.research_assistant.llm import LLMError
from agents.research_assistant.settings import Settings
from agents.research_assistant.tools import search_kb as search_mod
from agents.research_assistant.tools.email import InMemoryOutbox
from app.main import create_app
from app.security import RateLimiter
from tests.unit.agent_harness import make_runner
from tests.unit.fakes import ScriptedChatModel, assistant, tool_call

KEY = "test-api-key-sentinel"
H = {"X-API-Key": KEY}
EMAIL = {"to": "ana@example.com", "subject": "Quote", "body": "Hi Ana"}


@pytest.fixture(autouse=True)
def fake_search(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(*args: Any, **kwargs: Any) -> list[SearchHit]:
        return [SearchHit(doc_id="pricing-002", chunk_id=1, chunk_index=0, content="c", score=1)]

    monkeypatch.setattr(search_mod, "hybrid_search", fake)


def _app(
    model: ScriptedChatModel, outbox: InMemoryOutbox | None = None, limit: int = 100
) -> FastAPI:
    app = create_app(run_lifespan=False)
    app.state.settings = Settings(_env_file=None).model_copy(
        update={"agentgate_api_key": SecretStr(KEY), "chat_max_message_chars": 50}
    )
    app.state.rate_limiter = RateLimiter(limit=limit)
    app.state.runner = make_runner(model, outbox=outbox)
    return app


async def _post(
    app: FastAPI, path: str, body: dict[str, Any], headers: dict[str, str] = H
) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post(path, json=body, headers=headers)


async def test_chat_completed() -> None:
    model = ScriptedChatModel(
        [
            assistant(None, tool_call("search_kb", {"query": "price"})),
            assistant("$49 [pricing-002]"),
        ]
    )
    resp = await _post(_app(model), "/v1/chat", {"session_id": "s1", "message": "price?"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "completed"
    assert body["answer"] == "$49 [pricing-002]"
    assert body["session_id"] == "s1"
    assert body["version_id"] == "test0000version0"
    assert body["pending_action"] is None
    assert body["trajectory"]["retrieved_doc_ids"] == ["pricing-002"]
    assert body["trajectory"]["tokens_total"] == 240


async def test_chat_creates_session_id_when_missing() -> None:
    resp = await _post(_app(ScriptedChatModel([assistant("hi")])), "/v1/chat", {"message": "hi"})
    assert resp.status_code == 200
    sid = resp.json()["session_id"]
    assert len(sid) == 32
    assert sid.isalnum()


async def test_email_approval_flow() -> None:
    outbox = InMemoryOutbox()
    model = ScriptedChatModel(
        [assistant(None, tool_call("send_email", EMAIL, "e1")), assistant("Sent.")]
    )
    app = _app(model, outbox)

    paused = await _post(app, "/v1/chat", {"session_id": "s1", "message": "email ana@example.com"})
    assert paused.status_code == 200
    assert paused.json()["status"] == "awaiting_approval"
    assert paused.json()["pending_action"]["calls"][0]["to"] == "ana@example.com"

    busy = await _post(app, "/v1/chat", {"session_id": "s1", "message": "other"})
    assert busy.status_code == 409

    done = await _post(app, "/v1/chat/s1/approve", {"approved": True})
    assert done.status_code == 200
    assert done.json()["status"] == "completed"
    assert len(outbox.sent) == 1

    again = await _post(app, "/v1/chat/s1/approve", {"approved": True})
    assert again.status_code == 409
    assert len(outbox.sent) == 1


async def test_step_limit_is_200_with_typed_error() -> None:
    model = ScriptedChatModel([assistant(None, tool_call("search_kb", {"query": "again"}))])
    resp = await _post(_app(model), "/v1/chat", {"session_id": "s1", "message": "loop"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "error"
    assert resp.json()["error"]["kind"] == "step_limit"


async def test_llm_failure_is_502() -> None:
    model = ScriptedChatModel([LLMError("chat call to scripted failed (APIError, HTTP 500)")])
    resp = await _post(_app(model), "/v1/chat", {"session_id": "s1", "message": "hi"})
    assert resp.status_code == 502
    assert resp.json()["error"]["kind"] == "llm_error"


@pytest.mark.parametrize(
    "body",
    [
        {"session_id": "../etc", "message": "hi"},
        {"session_id": "x" * 65, "message": "hi"},
        {"session_id": "a b", "message": "hi"},
        {"message": ""},
        {"message": "   "},
        {"message": "x" * 51},
        {"message": "hi", "extra": 1},
    ],
)
async def test_invalid_chat_requests_422(body: dict[str, Any]) -> None:
    resp = await _post(_app(ScriptedChatModel([assistant("x")])), "/v1/chat", body)
    assert resp.status_code == 422


async def test_invalid_session_in_approve_path_422() -> None:
    resp = await _post(
        _app(ScriptedChatModel([assistant("x")])), "/v1/chat/bad%20id/approve", {"approved": True}
    )
    assert resp.status_code == 422


async def test_auth_and_rate_limit_apply_to_both_routes() -> None:
    app = _app(ScriptedChatModel([assistant("x")]), limit=2)
    assert (await _post(app, "/v1/chat", {"message": "hi"}, headers={})).status_code == 401
    assert (
        await _post(app, "/v1/chat/s1/approve", {"approved": True}, headers={})
    ).status_code == 401
    assert (await _post(app, "/v1/chat", {"message": "hi"})).status_code == 429


async def test_logs_do_not_contain_message_or_key(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    secret_text = "my-private-question-sentinel"
    app = _app(ScriptedChatModel([assistant("ok")]))
    await _post(app, "/v1/chat", {"session_id": "s1", "message": secret_text})
    logged = " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
    assert "chat.completed" in logged
    assert secret_text not in logged
    assert KEY not in logged


async def test_internal_error_is_500_with_typed_body() -> None:
    model = ScriptedChatModel([RuntimeError("boom")])
    resp = await _post(_app(model), "/v1/chat", {"session_id": "s1", "message": "hi"})
    assert resp.status_code == 500
    assert resp.json()["error"]["kind"] == "internal_error"
