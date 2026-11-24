"""FastAPI application factory."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI

from agents.research_assistant.checkpointer import open_checkpointer
from agents.research_assistant.db import check_embedding_dim, create_pool, migrate
from agents.research_assistant.graph import GraphLimits, build_graph
from agents.research_assistant.kb.embeddings import get_embedder
from agents.research_assistant.llm import ChatModel, get_chat_model
from agents.research_assistant.runner import AgentRunner
from agents.research_assistant.settings import Settings, get_settings
from agents.research_assistant.tools.email import PostgresOutbox
from agents.research_assistant.tools.registry import ToolDeps
from agents.research_assistant.tracing import get_langfuse
from agents.research_assistant.version import build_version, load_system_prompt
from app.logging import configure_logging
from app.routes import chat, health
from app.security import RateLimiter

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    run_lifespan: bool = True,
    chat_model: ChatModel | None = None,
) -> FastAPI:
    """Build the app.

    `run_lifespan=False` skips all I/O setup; unit tests then set `app.state.settings`,
    `rate_limiter` and `runner` themselves. `chat_model` overrides the LiteLLM model (tests).
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        cfg = settings or get_settings()
        configure_logging(cfg.log_level)
        check_embedding_dim(cfg)
        await migrate(cfg)
        url = cfg.database_url.get_secret_value()

        async with AsyncExitStack() as stack:
            app.state.pool = await create_pool(url)
            stack.push_async_callback(app.state.pool.close)
            checkpointer = await stack.enter_async_context(open_checkpointer(url))
            langfuse = get_langfuse(cfg)
            stack.callback(langfuse.shutdown)  # flushes pending spans

            version = build_version(cfg)
            graph = build_graph(
                model=chat_model or get_chat_model(cfg),
                deps=ToolDeps(
                    pool=app.state.pool,
                    embedder=get_embedder(cfg),
                    outbox=PostgresOutbox(app.state.pool),
                ),
                langfuse=langfuse,
                system_prompt=load_system_prompt(),
                limits=GraphLimits(
                    max_steps=cfg.agent_max_steps, max_tokens=cfg.agent_max_tokens_per_run
                ),
                checkpointer=checkpointer,
            )
            app.state.settings = cfg
            app.state.rate_limiter = RateLimiter(limit=cfg.rate_limit_per_minute)
            app.state.runner = AgentRunner(
                graph=graph,
                version=version,
                langfuse=langfuse,
                timeout_s=cfg.agent_timeout_seconds,
                max_steps=cfg.agent_max_steps,
            )
            logger.info(
                "app.started",
                extra={"version_id": version.version_id, "model": version.model},
            )
            yield

    app = FastAPI(title="AgentGate", lifespan=lifespan if run_lifespan else None)
    app.include_router(health.router)
    app.include_router(chat.router)
    return app


app = create_app()
