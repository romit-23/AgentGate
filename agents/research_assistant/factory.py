"""Wires the reference agent (pool, checkpointer, tracing, graph, runner) for the API and evals."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass

from langgraph.types import Checkpointer
from psycopg_pool import AsyncConnectionPool

from agentgate.adapters.base import AgentVersion
from agents.research_assistant.checkpointer import open_checkpointer
from agents.research_assistant.db import create_pool
from agents.research_assistant.graph import GraphLimits, build_graph
from agents.research_assistant.kb.embeddings import get_embedder
from agents.research_assistant.llm import ChatModel, get_chat_model
from agents.research_assistant.runner import AgentRunner
from agents.research_assistant.settings import Settings
from agents.research_assistant.tools.email import PostgresOutbox
from agents.research_assistant.tools.registry import ToolDeps
from agents.research_assistant.tracing import get_langfuse
from agents.research_assistant.version import build_version, load_system_prompt


@dataclass(frozen=True)
class AgentHandle:
    runner: AgentRunner
    pool: AsyncConnectionPool
    version: AgentVersion


@asynccontextmanager
async def open_agent(
    settings: Settings,
    *,
    chat_model: ChatModel | None = None,
    checkpointer: Checkpointer | None = None,
    pool_max_size: int = 5,
) -> AsyncIterator[AgentHandle]:
    """Open everything the agent needs and close it on exit.

    `checkpointer=None` opens the Postgres checkpointer (the API's sessions survive restarts);
    evals pass an in-memory one. Migrations are the caller's job.
    """
    url = settings.database_url.get_secret_value()
    async with AsyncExitStack() as stack:
        pool = await create_pool(url, max_size=pool_max_size)
        stack.push_async_callback(pool.close)
        if checkpointer is None:
            checkpointer = await stack.enter_async_context(open_checkpointer(url))
        langfuse = get_langfuse(settings)
        stack.callback(langfuse.shutdown)  # flushes pending spans

        version = build_version(settings)
        graph = build_graph(
            model=chat_model or get_chat_model(settings),
            deps=ToolDeps(pool=pool, embedder=get_embedder(settings), outbox=PostgresOutbox(pool)),
            langfuse=langfuse,
            system_prompt=load_system_prompt(),
            limits=GraphLimits(
                max_steps=settings.agent_max_steps, max_tokens=settings.agent_max_tokens_per_run
            ),
            checkpointer=checkpointer,
        )
        runner = AgentRunner(
            graph=graph,
            version=version,
            langfuse=langfuse,
            timeout_s=settings.agent_timeout_seconds,
            max_steps=settings.agent_max_steps,
        )
        yield AgentHandle(runner=runner, pool=pool, version=version)
