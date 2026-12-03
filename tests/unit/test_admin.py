"""POST /api/runs: fails closed, rate limit before the key, one run at a time. No real run."""

from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

from app.main import create_app
from app.routes import admin
from app.routes.admin import RunLauncher
from app.settings import AppSettings

KEY = "test-admin-key-not-a-secret"
REPO = Path(__file__).resolve().parents[2]


class FakeProc:
    def __init__(self) -> None:
        self.returncode: int | None = None
        self.done = asyncio.Event()

    async def wait(self) -> int:
        await self.done.wait()
        self.returncode = 0
        return 0

    def finish(self) -> None:
        self.done.set()


class FakeSpawn:
    def __init__(self) -> None:
        self.calls: list[tuple[tuple[str, ...], dict[str, Any]]] = []
        self.procs: list[FakeProc] = []

    async def __call__(self, *argv: str, **kw: Any) -> FakeProc:
        self.calls.append((argv, kw))
        proc = FakeProc()
        self.procs.append(proc)
        return proc


def _app(
    key: str | None, spawn: FakeSpawn, monkeypatch: pytest.MonkeyPatch, sha: str = "a" * 40
) -> FastAPI:
    monkeypatch.setattr(admin, "git_sha", lambda repo: sha)
    app = create_app(run_lifespan=False)
    app.state.app_settings = AppSettings(
        _env_file=None,
        agentgate_admin_key=SecretStr(key) if key is not None else None,
    )
    app.state.launcher = RunLauncher(repo=REPO, spawn=spawn)
    return app


async def _post(
    app: Any, body: dict[str, Any] | None = None, key: str | None = KEY
) -> httpx.Response:
    headers = {"X-Admin-Key": key} if key is not None else {}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post("/api/runs", json=body or {}, headers=headers)


async def test_starts_one_run_with_an_argv_list(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = FakeSpawn()
    app = _app(KEY, spawn, monkeypatch)
    resp = await _post(app, {"suite": "security", "limit": 3})
    assert resp.status_code == 202, resp.text
    body = resp.json()
    run_id = body["run_id"]
    assert uuid.UUID(run_id)
    assert body == {"run_id": run_id, "suite": "security", "status_url": f"/api/runs/{run_id}"}
    ((argv, kw),) = spawn.calls
    assert argv == (
        sys.executable,
        "-m",
        "agentgate",
        "run",
        "--version",
        "HEAD",
        "--suite",
        "security",
        "--run-id",
        run_id,
        "--limit",
        "3",
    )
    assert kw == {"cwd": str(REPO)}  # no shell=True, no env override

    busy = await _post(app)
    assert busy.status_code == 409 and run_id in busy.text
    assert len(spawn.calls) == 1

    spawn.procs[0].finish()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    again = await _post(app)
    assert again.status_code == 202
    assert len(spawn.calls) == 2


@pytest.mark.parametrize("key", [None, ""])
async def test_no_key_configured_is_503(key: str | None, monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = FakeSpawn()
    resp = await _post(_app(key, spawn, monkeypatch))
    assert resp.status_code == 503
    assert spawn.calls == []


@pytest.mark.parametrize("supplied", [None, "wrong", KEY + "x", KEY.upper()])
async def test_wrong_key_is_401(supplied: str | None, monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = FakeSpawn()
    resp = await _post(_app(KEY, spawn, monkeypatch), key=supplied)
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"] == "X-Admin-Key"
    assert spawn.calls == []


async def test_rate_limit_applies_before_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = FakeSpawn()
    app = _app(KEY, spawn, monkeypatch)
    codes = [
        (await _post(app, key="guess")).status_code
        for _ in range(admin.ADMIN_REQUESTS_PER_MINUTE + 2)
    ]
    assert codes[: admin.ADMIN_REQUESTS_PER_MINUTE] == [401] * admin.ADMIN_REQUESTS_PER_MINUTE
    assert codes[-1] == 429
    assert (await _post(app)).status_code == 429  # the right key doesn't skip the limit
    assert spawn.calls == []


async def test_untraceable_checkout_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = FakeSpawn()
    resp = await _post(_app(KEY, spawn, monkeypatch, sha="unknown"))
    assert resp.status_code == 503 and "AGENTGATE_GIT_SHA" in resp.text
    assert spawn.calls == []


@pytest.mark.parametrize(
    "body",
    [{"suite": "all"}, {"suite": "golden; rm -rf /"}, {"limit": 0}, {"limit": 5000}, {"extra": 1}],
)
async def test_invalid_bodies_are_422(
    body: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    spawn = FakeSpawn()
    resp = await _post(_app(KEY, spawn, monkeypatch), body)
    assert resp.status_code == 422
    assert spawn.calls == []


async def test_openapi_documents_the_trigger() -> None:
    app = create_app(run_lifespan=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        spec = (await client.get("/openapi.json")).json()
    post = spec["paths"]["/api/runs"]["post"]
    assert {"202", "401", "409", "429", "503"} <= set(post["responses"])
