"""FastAPI application factory."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from agentgate.config import ConfigError, load_config
from agentgate.reads import PostgresReader
from agentgate.settings import GateSettings
from agents.research_assistant.db import check_embedding_dim, migrate
from agents.research_assistant.factory import open_agent
from agents.research_assistant.llm import ChatModel
from agents.research_assistant.settings import Settings, get_settings
from app.headers import SecurityHeaders
from app.logging import configure_logging
from app.routes import admin, api, chat, dashboard, health
from app.security import RateLimiter
from app.settings import AppSettings

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parent / "static"


def success_threshold() -> float:
    """agentgate.yaml's success threshold, which decides what a failing case is on the pages."""
    gate_settings = GateSettings()
    try:
        cfg = load_config(Path(gate_settings.agentgate_config), settings=gate_settings)
    except ConfigError as exc:
        logger.warning("app.gate_config_unavailable", extra={"error": str(exc)})
        return api.DEFAULT_SUCCESS_THRESHOLD
    return cfg.scoring.success_threshold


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
            app.state.reader = PostgresReader(agent.pool)
            app.state.success_threshold = success_threshold()
            logger.info(
                "app.started",
                extra={"version_id": agent.version.version_id, "model": agent.version.model},
            )
            yield

    app = FastAPI(
        title="AgentGate",
        summary="Release gate for LLM agents: results API and dashboard.",
        lifespan=lifespan if run_lifespan else None,
        redoc_url=None,
    )
    app.state.app_settings = AppSettings()
    app.add_middleware(SecurityHeaders)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.include_router(health.router)
    app.include_router(chat.router)
    app.include_router(api.router)
    app.include_router(admin.router)
    app.include_router(dashboard.router)
    return app


app = create_app()
