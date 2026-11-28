"""Langfuse spans captured in memory (no network)."""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from langfuse import Langfuse
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr

from agents.research_assistant.kb.search import SearchHit
from agents.research_assistant.settings import Settings
from agents.research_assistant.tools import search_kb as search_mod
from agents.research_assistant.tracing import get_langfuse
from tests.unit.agent_harness import TEST_VERSION, make_runner
from tests.unit.fakes import ScriptedChatModel, assistant, tool_call


def attr(span: Any, key: str) -> Any:
    return dict(span.attributes or {}).get(key)


@pytest.fixture
def traced() -> Iterator[tuple[Langfuse, InMemorySpanExporter]]:
    exporter = InMemorySpanExporter()
    # Langfuse caches its tracer per public key, so each test needs its own key.
    lf = Langfuse(
        public_key=f"pk-lf-test-{uuid.uuid4().hex}",
        secret_key="sk-lf-test",
        base_url="http://127.0.0.1:9",
        span_exporter=exporter,
        tracer_provider=TracerProvider(),
    )
    yield lf, exporter
    lf.shutdown()


@pytest.fixture(autouse=True)
def fake_search(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(*args: Any, **kwargs: Any) -> list[SearchHit]:
        return [SearchHit(doc_id="pricing-002", chunk_id=1, chunk_index=0, content="c", score=1)]

    monkeypatch.setattr(search_mod, "hybrid_search", fake)


async def test_run_emits_linked_spans_with_metadata(
    traced: tuple[Langfuse, InMemorySpanExporter],
) -> None:
    lf, exporter = traced
    model = ScriptedChatModel(
        [
            assistant(None, tool_call("search_kb", {"query": "price"}, "c1")),
            assistant(None, tool_call("calculator", {"expression": "2*3"}, "c2")),
            assistant("6"),
        ]
    )
    out = await make_runner(model, langfuse=lf).chat("sess-42", "q")
    lf.flush()
    spans = exporter.get_finished_spans()
    by_name: dict[str, list[Any]] = {}
    for s in spans:
        by_name.setdefault(s.name, []).append(s)

    assert set(by_name) >= {"agent.run", "llm", "tool.search_kb", "tool.calculator"}
    assert len(by_name["llm"]) == 3
    types = {s.name: attr(s, "langfuse.observation.type") for s in spans}
    assert types["agent.run"] == "agent"
    assert types["llm"] == "generation"
    assert types["tool.search_kb"] == "retriever"
    assert types["tool.calculator"] == "tool"

    root = by_name["agent.run"][0]
    for s in spans:
        assert s.context.trace_id == root.context.trace_id
        assert attr(s, "session.id") == "sess-42"
        assert attr(s, "langfuse.version") == TEST_VERSION.version_id
        assert attr(s, "langfuse.trace.metadata.version_id") == (f'"{TEST_VERSION.version_id}"')
        # eval placeholders are omitted until M3 sets them
        assert "langfuse.trace.metadata.eval_run_id" not in dict(s.attributes or {})

    assert out.trajectory.trace_id is not None
    assert re.fullmatch(r"[0-9a-f]{32}", out.trajectory.trace_id)
    assert out.trajectory.trace_id == format(root.context.trace_id, "032x")


async def test_eval_ids_are_propagated_when_given(
    traced: tuple[Langfuse, InMemorySpanExporter],
) -> None:
    lf, exporter = traced
    runner = make_runner(ScriptedChatModel([assistant("ok")]), langfuse=lf)
    await runner.chat("s1", "q", eval_run_id="run-1", case_id="case-7")
    lf.flush()
    root = next(s for s in exporter.get_finished_spans() if s.name == "agent.run")
    assert attr(root, "langfuse.trace.metadata.eval_run_id") == '"run-1"'
    assert attr(root, "langfuse.trace.metadata.case_id") == '"case-7"'


async def test_eval_ids_are_propagated_on_approval_resume(
    traced: tuple[Langfuse, InMemorySpanExporter],
) -> None:
    lf, exporter = traced
    email = {"to": "ana@example.com", "subject": "Quote", "body": "Hi"}
    model = ScriptedChatModel([assistant(None, tool_call("send_email", email)), assistant("Sent.")])
    runner = make_runner(model, langfuse=lf)
    await runner.chat("s1", "email ana@example.com", eval_run_id="run-1", case_id="case-7")
    await runner.approve("s1", approved=True, eval_run_id="run-1", case_id="case-7")
    lf.flush()
    roots = [s for s in exporter.get_finished_spans() if s.name == "agent.run"]
    assert len(roots) == 2
    assert all(attr(r, "langfuse.trace.metadata.case_id") == '"case-7"' for r in roots)


async def test_generation_span_has_usage_and_cost(
    traced: tuple[Langfuse, InMemorySpanExporter],
) -> None:
    lf, exporter = traced
    await make_runner(ScriptedChatModel([assistant("ok")]), langfuse=lf).chat("s1", "q")
    lf.flush()
    gen = next(s for s in exporter.get_finished_spans() if s.name == "llm")
    usage = str(attr(gen, "langfuse.observation.usage_details"))
    cost = str(attr(gen, "langfuse.observation.cost_details"))
    assert '"input": 100' in usage
    assert '"output": 20' in usage
    assert "0.001" in cost


def test_get_langfuse_disabled_without_keys() -> None:
    lf = get_langfuse(Settings(_env_file=None).model_copy(update={"langfuse_public_key": None}))
    with lf.start_as_current_observation(name="x"):
        assert lf.get_current_trace_id() is None


def test_get_langfuse_enabled_with_keys() -> None:
    settings = Settings(_env_file=None).model_copy(
        update={
            "langfuse_public_key": "pk-lf-x",
            "langfuse_secret_key": SecretStr("sk-lf-x"),
            "langfuse_host": "http://127.0.0.1:9",
        }
    )
    lf = get_langfuse(settings)
    try:
        with lf.start_as_current_observation(name="x"):
            assert lf.get_current_trace_id() is not None
    finally:
        lf.shutdown()
