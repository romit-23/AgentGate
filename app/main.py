"""FastAPI application factory."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from agents.research_assistant.db import check_embedding_dim, migrate
from agents.research_assistant.factory import open_agent
from agents.research_assistant.llm import ChatModel
from agents.research_assistant.settings import Settings, get_settings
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

        async with open_agent(cfg, chat_model=chat_model) as agent:
            app.state.pool = agent.pool
            app.state.runner = agent.runner
            app.state.settings = cfg
            app.state.rate_limiter = RateLimiter(limit=cfg.rate_limit_per_minute)
            logger.info(
                "app.started",
                extra={"version_id": agent.version.version_id, "model": agent.version.model},
            )
            yield

    app = FastAPI(title="AgentGate", lifespan=lifespan if run_lifespan else None)
    app.include_router(health.router)
    app.include_router(chat.router)
    return app


app = create_app()
