"""FastAPI application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from agents.research_assistant.db import check_embedding_dim, create_pool, migrate
from agents.research_assistant.settings import Settings, get_settings
from app.logging import configure_logging
from app.routes import health


def create_app(settings: Settings | None = None, run_lifespan: bool = True) -> FastAPI:
    """Build the app. `run_lifespan=False` skips DB setup (unit tests override `get_pool`)."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        cfg = settings or get_settings()
        configure_logging(cfg.log_level)
        check_embedding_dim(cfg)
        await migrate(cfg)
        app.state.pool = await create_pool(cfg.database_url.get_secret_value())
        try:
            yield
        finally:
            await app.state.pool.close()

    app = FastAPI(title="AgentGate", lifespan=lifespan if run_lifespan else None)
    app.include_router(health.router)
    return app


app = create_app()
