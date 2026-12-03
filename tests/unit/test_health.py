from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx

from app.main import create_app
from app.routes.health import get_pool


class _FakeConn:
    def __init__(self, fail: bool) -> None:
        self.fail = fail

    async def execute(self, sql: str, *args: Any) -> None:
        if self.fail:
            raise ConnectionError("password authentication failed for user secretuser")


class _FakePool:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    @asynccontextmanager
    async def connection(
        self,
        timeout: float | None = None,  # noqa: ASYNC109 - mirrors psycopg_pool's signature
    ) -> AsyncIterator[_FakeConn]:
        yield _FakeConn(self.fail)


async def _get(fail: bool) -> httpx.Response:
    app = create_app(run_lifespan=False)
    app.dependency_overrides[get_pool] = lambda: _FakePool(fail)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get("/health")


async def test_health_ok() -> None:
    resp = await _get(fail=False)
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "db": "ok"}


async def test_health_db_down_returns_503_without_leaking_details() -> None:
    resp = await _get(fail=True)
    assert resp.status_code == 503
    assert resp.json() == {"status": "degraded", "db": "error"}
    assert "secretuser" not in resp.text


async def test_livez_does_not_touch_the_database() -> None:
    app = create_app(run_lifespan=False)
    app.dependency_overrides[get_pool] = lambda: _FakePool(fail=True)  # must not matter
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/livez")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
