from __future__ import annotations

import httpx
import pytest
from fastapi import Depends, FastAPI, Request
from pydantic import SecretStr

from agents.research_assistant.settings import Settings
from app.security import RateLimiter, rate_limit, require_api_key


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_rate_limiter_allows_up_to_limit_then_blocks() -> None:
    clock = FakeClock()
    limiter = RateLimiter(limit=3, window_s=60, clock=clock)
    assert [limiter.hit("1.1.1.1") for _ in range(3)] == [None, None, None]
    retry = limiter.hit("1.1.1.1")
    assert retry is not None
    assert 0 < retry <= 60


def test_rate_limiter_is_per_key() -> None:
    limiter = RateLimiter(limit=1, window_s=60, clock=FakeClock())
    assert limiter.hit("a") is None
    assert limiter.hit("a") is not None
    assert limiter.hit("b") is None


def test_rate_limiter_window_slides() -> None:
    clock = FakeClock()
    limiter = RateLimiter(limit=2, window_s=60, clock=clock)
    limiter.hit("a")
    clock.now += 30
    limiter.hit("a")
    assert limiter.hit("a") is not None
    clock.now += 31  # first hit is now outside the window
    assert limiter.hit("a") is None


def test_rate_limiter_forgets_idle_keys() -> None:
    clock = FakeClock()
    limiter = RateLimiter(limit=1, window_s=60, clock=clock, sweep_threshold=2)
    for key in ("a", "b", "c"):
        limiter.hit(key)
    clock.now += 61
    limiter.hit("d")
    assert limiter.tracked_keys() == 1


def _app(api_key: str | None, limit: int = 100) -> FastAPI:
    app = FastAPI()
    settings = Settings(_env_file=None).model_copy(
        update={"agentgate_api_key": SecretStr(api_key) if api_key else None}
    )
    app.state.settings = settings
    app.state.rate_limiter = RateLimiter(limit=limit)

    @app.get("/p", dependencies=[Depends(rate_limit), Depends(require_api_key)])
    async def protected() -> dict[str, str]:
        return {"ok": "yes"}

    return app


async def _get(app: FastAPI, headers: dict[str, str] | None = None) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get("/p", headers=headers or {})


async def test_valid_key_passes() -> None:
    resp = await _get(_app("k-123"), {"X-API-Key": "k-123"})
    assert resp.status_code == 200


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}, {"X-API-Key": ""}])
async def test_missing_or_wrong_key_401(headers: dict[str, str]) -> None:
    resp = await _get(_app("k-123"), headers)
    assert resp.status_code == 401
    assert "k-123" not in resp.text


async def test_unconfigured_key_fails_closed_503() -> None:
    resp = await _get(_app(None), {"X-API-Key": "anything"})
    assert resp.status_code == 503
    assert resp.json() == {"detail": "API key not configured"}


async def test_rate_limit_429_with_retry_after() -> None:
    app = _app("k", limit=2)
    codes = [(await _get(app, {"X-API-Key": "k"})).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    last = await _get(app, {"X-API-Key": "k"})
    assert int(last.headers["Retry-After"]) >= 1


async def test_rate_limit_counts_unauthenticated_requests() -> None:
    app = _app("k", limit=2)
    for _ in range(2):
        await _get(app, {"X-API-Key": "guess"})
    assert (await _get(app, {"X-API-Key": "k"})).status_code == 429


def _ip_app(trust: bool) -> FastAPI:
    from app.security import client_ip
    from app.settings import AppSettings

    app = FastAPI()
    app.state.app_settings = AppSettings(_env_file=None, agentgate_trust_fly_client_ip=trust)

    @app.get("/ip")
    async def ip(request: Request) -> dict[str, str]:
        return {"ip": client_ip(request)}

    return app


async def _ip(app: FastAPI, headers: dict[str, str] | None = None) -> str:
    transport = httpx.ASGITransport(app=app, client=("10.0.0.1", 1234))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/ip", headers=headers)
    return str(resp.json()["ip"])


async def test_fly_client_ip_is_ignored_unless_trusted() -> None:
    assert await _ip(_ip_app(False), {"Fly-Client-IP": "1.2.3.4"}) == "10.0.0.1"


async def test_fly_client_ip_is_used_when_trusted() -> None:
    app = _ip_app(True)
    assert await _ip(app, {"Fly-Client-IP": " 1.2.3.4 "}) == "1.2.3.4"
    assert await _ip(app) == "10.0.0.1"  # header missing: the peer address
    assert len(await _ip(app, {"Fly-Client-IP": "x" * 500})) == 64  # bounded key size


async def test_require_agent_refuses_on_a_dashboard_only_server() -> None:
    from app.security import require_agent
    from app.settings import AppSettings

    app = FastAPI()

    @app.get("/x", dependencies=[Depends(require_agent)])
    async def x() -> dict[str, bool]:
        return {"ok": True}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        app.state.app_settings = AppSettings(_env_file=None, agentgate_serve_agent=False)
        assert (await client.get("/x")).status_code == 503
        app.state.app_settings = AppSettings(_env_file=None)
        assert (await client.get("/x")).status_code == 200
