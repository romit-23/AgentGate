"""Builds an AgentRunner over an in-memory checkpointer for unit tests."""

from __future__ import annotations

from typing import Any

from langfuse import Langfuse
from langgraph.checkpoint.memory import InMemorySaver

from agentgate.adapters.base import AgentVersion
from agents.research_assistant.graph import GraphLimits, build_graph
from agents.research_assistant.runner import AgentRunner
from agents.research_assistant.tools.email import InMemoryOutbox
from tests.unit.fakes import ScriptedChatModel, make_deps

TEST_VERSION = AgentVersion(
    version_id="test0000version0",
    model="scripted",
    temperature="default",
    prompt_hashes={},
    tool_config={},
    retrieval_config={},
)


def disabled_langfuse() -> Langfuse:
    return Langfuse(tracing_enabled=False)


def make_runner(
    model: ScriptedChatModel,
    *,
    outbox: InMemoryOutbox | None = None,
    langfuse: Langfuse | None = None,
    max_steps: int = 8,
    max_tokens: int = 20_000,
    timeout_s: float = 30.0,
    checkpointer: Any = None,
) -> AgentRunner:
    lf = langfuse or disabled_langfuse()
    graph = build_graph(
        model=model,
        deps=make_deps(outbox),
        langfuse=lf,
        system_prompt="You are a test assistant.",
        limits=GraphLimits(max_steps=max_steps, max_tokens=max_tokens),
        checkpointer=checkpointer or InMemorySaver(),
    )
    return AgentRunner(
        graph=graph,
        version=TEST_VERSION,
        langfuse=lf,
        timeout_s=timeout_s,
        max_steps=max_steps,
    )
