from __future__ import annotations

import asyncio
import logging
from typing import cast

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from psycopg_pool import AsyncConnectionPool

logger = logging.getLogger(__name__)
router = APIRouter()

DB_TIMEOUT_SECONDS = 2.0


def get_pool(request: Request) -> AsyncConnectionPool:
    return cast(AsyncConnectionPool, request.app.state.pool)


@router.get("/health")
async def health(pool: AsyncConnectionPool = Depends(get_pool)) -> JSONResponse:  # noqa: B008
    try:
        # Bound both pool checkout and the query itself.
        async with asyncio.timeout(DB_TIMEOUT_SECONDS):
            async with pool.connection(timeout=DB_TIMEOUT_SECONDS) as conn:
                await conn.execute("SELECT 1")
    except Exception as exc:
        # Probes run every few seconds: log the failure type, not a full traceback each time.
        logger.warning("health.db_error", extra={"error_type": type(exc).__name__})
        return JSONResponse(status_code=503, content={"status": "degraded", "db": "error"})
    return JSONResponse(status_code=200, content={"status": "ok", "db": "ok"})


@router.get("/livez")
async def livez() -> dict[str, str]:
    """Liveness for the platform's health check. No database query, so Neon can suspend."""
    return {"status": "ok"}
