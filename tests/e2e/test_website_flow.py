"""End to end in a real browser (Playwright, the system's Google Chrome): homepage -> the video
plays -> sign-in through a fake GitHub -> `/app` -> a repository -> one decision -> sign out.

The website runs in this process (uvicorn in a thread) with the fakes the unit tests use: an
in-memory store and a fake GitHub API. Sign-in sends the browser to a fake GitHub authorize
page on the same server (`web.accounts.authorize_url` patched), which sends it back to the
callback as GitHub would after "Authorize". Chrome resolves no host but localhost, so nothing
can leave the machine, and any request that tries, or any console error (a CSP violation is
one), fails the test.

    make test-e2e        # uv run --group e2e pytest -m e2e tests/e2e
"""

from __future__ import annotations

import asyncio
import os
import re
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs

import pytest
import uvicorn
from fastapi import Request
from fastapi.responses import RedirectResponse
from pydantic import SecretStr

import web.accounts
from tests.unit.test_web_dashboards import AGENT, ALICE, INSTALL, OTHER, result, save
from tests.unit.web_fakes import FakeGitHub, MemoryStore
from web.app import create_app
from web.github import AUTHORIZE_URL, GitHubUser, authorize_url
from web.settings import WebSettings
from web.store import Installation, Repo

playwright_api = pytest.importorskip("playwright.sync_api", reason="uv run --group e2e")

pytestmark = pytest.mark.e2e

FAKE_AUTHORIZE = "/fake-github/login/oauth/authorize"


@dataclass
class Site:
    origin: str
    authorized: list[dict[str, list[str]]] = field(default_factory=list)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _store() -> MemoryStore:
    store = MemoryStore()

    async def fill() -> None:
        await store.save_installation(
            Installation(INSTALL, 4242, "octo-org", "Organization"),
            [Repo(AGENT, "octo-org/agent", True), Repo(OTHER, "octo-org/other", False)],
        )

    asyncio.run(fill())
    verdicts = ("pass", "warn", "block", "pass", "block")
    save(store, *(result(AGENT, n, verdict=v, days_ago=6 - n) for n, v in enumerate(verdicts, 1)))
    return store


@pytest.fixture(scope="module")
def site() -> Iterator[Site]:
    port = _free_port()
    s = Site(f"http://localhost:{port}")
    cfg = WebSettings(
        _env_file=None,
        web_site_url=s.origin,
        web_app_url=s.origin,
        web_database_url=SecretStr("postgresql://unused"),
        github_app_client_id="Iv23li-client",
        github_app_client_secret=SecretStr("not-a-real-secret"),
        github_app_slug="agentgate-test",
    )
    gh = FakeGitHub(who=GitHubUser(1, "alice", None), grants=ALICE)
    app = create_app(cfg, github=gh, open_store=_store().open)

    @app.get(FAKE_AUTHORIZE)
    async def fake_github(request: Request) -> RedirectResponse:
        query = parse_qs(request.url.query)
        s.authorized.append(query)
        back = f"{query['redirect_uri'][0]}?code=good-code&state={query['state'][0]}"
        return RedirectResponse(back, status_code=302)

    def local_authorize_url(*args: str) -> str:
        return authorize_url(*args).replace(AUTHORIZE_URL, s.origin + FAKE_AUTHORIZE, 1)

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(web.accounts, "authorize_url", local_authorize_url)
        thread.start()
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline, "the website didn't start"
            time.sleep(0.05)
        yield s
        server.should_exit = True
        thread.join(5)


@pytest.fixture
def page(site: Site) -> Iterator[Any]:
    channel = os.environ.get("E2E_BROWSER_CHANNEL", "chrome")  # Chrome plays the mp4 (H.264)
    with playwright_api.sync_playwright() as p:
        browser = p.chromium.launch(
            channel=channel or None,
            args=[
                "--autoplay-policy=no-user-gesture-required",
                # Nothing but this machine: any other host fails to resolve.
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost",
            ],
        )
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        problems: list[str] = []

        def outside(route: Any) -> None:
            problems.append(f"left the site: {route.request.url}")
            route.abort()

        context.route(lambda url: not url.startswith(site.origin), outside)
        pg = context.new_page()

        def console(message: Any) -> None:
            if message.type == "error":
                problems.append(f"console: {message.text}")

        pg.on("console", console)
        pg.on("pageerror", lambda e: problems.append(f"page error: {e}"))

        def failed(request: Any) -> None:
            # A load the browser cancels because the test moved on (often the favicon) isn't
            # the site's fault; anything else is.
            if request.failure != "net::ERR_ABORTED":
                problems.append(f"request failed: {request.url} ({request.failure})")

        pg.on("requestfailed", failed)
        yield pg
        context.close()
        browser.close()
        assert problems == []


def test_homepage_to_a_decision_and_out(site: Site, page: Any) -> None:
    pg, expect, origin = page, playwright_api.expect, site.origin

    # The homepage, and its video plays, with captions.
    pg.goto(origin + "/")
    expect(pg.get_by_role("heading", level=1)).to_be_visible()
    video = pg.locator("#video video")
    video.scroll_into_view_if_needed()
    video.evaluate("v => { v.muted = true; return v.play(); }")
    pg.wait_for_function(
        "() => document.querySelector('#video video').currentTime > 0.5", timeout=15000
    )
    cues = video.evaluate(
        "v => new Promise(ok => { const t = v.textTracks[0]; t.mode = 'hidden';"
        " const n = () => t.cues && t.cues.length ? ok(t.cues.length) : setTimeout(n, 50); n(); })"
    )
    assert cues > 10
    video.evaluate("v => v.pause()")

    # Sign in: the nav, the sign-in page, "GitHub", back to /app.
    pg.get_by_role("link", name="Sign in").first.click()
    expect(pg).to_have_url(origin + "/signin")
    pg.get_by_role("link", name="Continue with GitHub").click()
    expect(pg).to_have_url(origin + "/app")
    [query] = site.authorized
    assert query["client_id"] == ["Iv23li-client"] and query["code_challenge_method"] == ["S256"]

    # The repository list, then one repository with its charts and their keyboard readout.
    expect(pg.get_by_role("link", name="octo-org/agent")).to_be_visible()
    expect(pg.get_by_text("octo-org/other")).to_be_visible()
    pg.get_by_role("link", name="octo-org/agent").click()
    expect(pg).to_have_url(origin + "/app/octo-org/agent")
    pg.locator("[data-chart] svg").first.focus()
    tip = pg.locator("[data-chart] .chart-tip").first
    expect(tip).to_be_visible()
    expect(tip).to_contain_text("PR #5")
    pg.keyboard.press("Home")
    expect(tip).to_contain_text("PR #1")
    pg.keyboard.press("Escape")
    expect(tip).to_be_hidden()

    # One decision's report.
    pg.get_by_role("link", name="PR #3", exact=True).click()
    expect(pg).to_have_url(re.compile(r"/app/octo-org/agent/decisions/[0-9a-f-]{36}$"))
    expect(pg.get_by_text("Retrieval recall@5").first).to_be_visible()

    # Sign out from Settings; the dashboard is closed again.
    pg.goto(origin + "/app/settings")
    pg.get_by_role("button", name="Sign out").click()
    expect(pg.get_by_role("heading", name="You're signed out")).to_be_visible()
    pg.goto(origin + "/app")
    expect(pg).to_have_url(origin + "/signin")
