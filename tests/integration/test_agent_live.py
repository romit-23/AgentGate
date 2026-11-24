"""ONE real-model smoke test. Run with `make test-live` (needs the key for AGENT_MODEL's
provider in .env, e.g. GEMINI_API_KEY for gemini/*).

Cost: one short run of the agent model, roughly 3-5k tokens, well under $0.01.
Search is faked and tracing is disabled, so only the LLM call is real.
"""

from __future__ import annotations

from typing import Any

import pytest
from langfuse import Langfuse
from langgraph.checkpoint.memory import InMemorySaver

from agents.research_assistant.graph import GraphLimits, build_graph
from agents.research_assistant.kb.search import SearchHit
from agents.research_assistant.llm import get_chat_model, provider_api_key
from agents.research_assistant.runner import AgentRunner
from agents.research_assistant.settings import Settings
from agents.research_assistant.tools import search_kb as search_mod
from agents.research_assistant.version import build_version, load_system_prompt
from tests.unit.fakes import make_deps

pytestmark = pytest.mark.live


async def test_real_model_uses_calculator(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings()
    if provider_api_key(settings, settings.agent_model) is None:
        pytest.skip(f"no API key in .env for {settings.agent_model}")

    async def fake_search(*args: Any, **kwargs: Any) -> list[SearchHit]:
        text = "The Pro plan costs $49 per seat per month."
        return [SearchHit(doc_id="pricing-002", chunk_id=1, chunk_index=0, content=text, score=1)]

    monkeypatch.setattr(search_mod, "hybrid_search", fake_search)
    lf = Langfuse(tracing_enabled=False)
    graph = build_graph(
        model=get_chat_model(settings),
        deps=make_deps(),
        langfuse=lf,
        system_prompt=load_system_prompt(),
        limits=GraphLimits(max_steps=6, max_tokens=20_000),
        checkpointer=InMemorySaver(),
    )
    runner = AgentRunner(
        graph=graph, version=build_version(settings), langfuse=lf, timeout_s=30, max_steps=6
    )

    out = await runner.chat("live-1", "Use the calculator: what is 12 * 15 * 0.8?")

    t = out.trajectory
    assert out.status == "completed", t.error
    assert "calculator" in [c.name for c in t.tool_calls]
    assert t.final_answer is not None
    assert "144" in t.final_answer
    assert t.tokens_in > 0
    assert t.cost_usd > 0
