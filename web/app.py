"""The public website (ADR 0014): homepage, sign-in and sign-up pages, legal drafts.

    uv run uvicorn web.app:app --port 8001

Public pages, plus the account routes (`web/accounts.py`) once accounts are configured. The
public pages are exported as static files for Cloudflare Pages (`web/export.py`); this app
serves the same pages for local development and is the export's source. It must never
import the agent stack (LangGraph, LiteLLM, `agents/`): the dynamic part will run as a small
serverless function (Vercel Hobby).
"""

from __future__ import annotations

import logging
import traceback
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.headers import SecurityHeaders
from web.accounts import router as accounts_router
from web.dashboards import router as dashboards_router
from web.github import GitHubOAuth, HttpGitHub
from web.ingest import router as ingest_router
from web.limits import Limiter
from web.oidc import ActionsTokenVerifier
from web.render import STATIC_DIR, Page, render, transcript
from web.settings import WebSettings
from web.store import OpenStore, PostgresStore, UploadLimits, WebStore
from web.webhooks import router as webhooks_router

log = logging.getLogger(__name__)

__all__ = ["CSP", "PAGES", "STATIC_DIR", "Page", "create_app", "render", "transcript"]

# The dashboard's policy, plus self-hosted fonts, the demo video, and GitHub avatars on the
# account pages. Nothing inline, no CDN.
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data: https://avatars.githubusercontent.com; "
    "font-src 'self'; media-src 'self'; connect-src 'self'; manifest-src 'self'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)

PAGES = (
    Page(
        "/",
        "index.html",
        "AgentGate: stop shipping worse AI agents",
        "A release gate for LLM agents. AgentGate tests every pull request that changes your "
        "agent, old version against new, and blocks the merge when quality, safety, cost or "
        "speed get worse.",
        motion=True,
    ),
    Page(
        "/signin",
        "auth.html",
        "Sign in · AgentGate",
        "Sign in to AgentGate with GitHub to see every verdict for your repositories.",
        indexed=False,
        variant="signin",
    ),
    Page(
        "/signup",
        "auth.html",
        "Create a free account · AgentGate",
        "Create a free AgentGate account with GitHub. No password; only scores, latency and "
        "cost are stored, never your prompts or your agent's answers.",
        indexed=False,
        variant="signup",
    ),
    Page(
        "/privacy",
        "privacy.html",
        "Privacy (draft) · AgentGate",
        "What the AgentGate website stores, and how to delete it.",
    ),
    Page(
        "/terms",
        "terms.html",
        "Terms (draft) · AgentGate",
        "The terms for using the AgentGate website.",
    ),
)
BY_PATH = {p.path: p for p in PAGES}
NOT_FOUND = Page("/404", "error.html", "Page not found · AgentGate", "", indexed=False)
SERVER_ERROR = Page("/500", "error.html", "Something went wrong · AgentGate", "", indexed=False)


def robots(settings: WebSettings) -> str:
    return f"User-agent: *\nAllow: /\nSitemap: {settings.web_site_url}/sitemap.xml\n"


def sitemap(settings: WebSettings) -> str:
    urls = "".join(
        f"  <url><loc>{settings.web_site_url}{p.path}</loc></url>\n" for p in PAGES if p.indexed
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{urls}</urlset>\n"
    )


def error_page(status: int, settings: WebSettings) -> str:
    if status == 404:
        return render(
            NOT_FOUND,
            settings,
            status=404,
            heading="Page not found",
            message="There's no page at this address.",
        )
    return render(
        SERVER_ERROR,
        settings,
        status=status,
        heading="Something went wrong",
        message="The page couldn't be shown. Try again in a moment.",
    )


def postgres_store(database_url: str) -> OpenStore:
    def open_store() -> AbstractAsyncContextManager[WebStore]:
        @asynccontextmanager
        async def cm() -> AsyncIterator[WebStore]:
            async with PostgresStore.connect(database_url) as store:
                yield store

        return cm()

    return open_store


def create_app(
    settings: WebSettings | None = None,
    *,
    github: GitHubOAuth | None = None,
    open_store: OpenStore | None = None,
    oidc: ActionsTokenVerifier | None = None,
    upload_limits: UploadLimits | None = None,
    limiter: Limiter | None = None,
) -> FastAPI:
    """The website. `github`, `open_store` and `oidc` replace GitHub, Postgres and GitHub's
    OIDC keys in tests. Each group of routes is mounted only once it is configured. Rate limits
    (`web/limits.py`) key their counters with a secret derived from the database URL."""
    cfg = settings or WebSettings()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.web_settings = cfg
    https_only = (cfg.web_app_url or cfg.web_site_url).startswith("https://")
    app.add_middleware(SecurityHeaders, csp=CSP, docs_csp=CSP, hsts=https_only)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    if cfg.web_database_url is not None and limiter is None:
        limiter = Limiter(
            cfg.web_database_url.get_secret_value().encode(), cfg.web_client_ip_header
        )
    if cfg.accounts_live:
        client_id, secret, db = (
            cfg.github_app_client_id,
            cfg.github_app_client_secret,
            cfg.web_database_url,
        )
        if client_id is None or secret is None or db is None or limiter is None:  # checked above
            raise RuntimeError("accounts are live without their credentials")
        gh = github or HttpGitHub(client_id, secret.get_secret_value())
        store = open_store or postgres_store(db.get_secret_value())
        app.include_router(accounts_router(cfg, gh, store, limiter))
        app.include_router(dashboards_router(cfg, store))
    if cfg.webhooks_live or cfg.ingest_live:
        db = cfg.web_database_url
        if db is None or limiter is None:  # both checked the database
            raise RuntimeError("repository routes are live without a database")
        store = open_store or postgres_store(db.get_secret_value())
        if cfg.webhooks_live:
            app.include_router(webhooks_router(cfg, store))
        if cfg.ingest_live and cfg.web_app_url is not None:
            verifier = oidc or ActionsTokenVerifier(audience=cfg.web_app_url)
            app.include_router(ingest_router(cfg, verifier, store, limiter, upload_limits))

    # Deployed, the app (Vercel) and the public site (Cloudflare Pages) have different origins:
    # the app then sends its public paths to the site instead of serving a second copy.
    elsewhere = cfg.web_app_url is not None and cfg.web_app_url != cfg.web_site_url

    def page_route(page: Page) -> None:
        async def handler() -> Response:
            if elsewhere:
                return RedirectResponse(cfg.web_site_url + page.path, status_code=308)
            return HTMLResponse(render(page, cfg))

        app.add_api_route(page.path, handler, methods=["GET", "HEAD"], include_in_schema=False)

    for page in PAGES:
        page_route(page)

    @app.get("/robots.txt", include_in_schema=False)
    async def robots_txt() -> PlainTextResponse:
        # The app's own pages are behind sign-in or `noindex`: nothing there to crawl.
        return PlainTextResponse("User-agent: *\nDisallow: /\n" if elsewhere else robots(cfg))

    @app.get("/sitemap.xml", include_in_schema=False)
    async def sitemap_xml() -> Response:
        if elsewhere:
            return RedirectResponse(cfg.web_site_url + "/sitemap.xml", status_code=308)
        return Response(sitemap(cfg), media_type="application/xml")

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> FileResponse:
        return FileResponse(STATIC_DIR / "img" / "favicon.ico", media_type="image/x-icon")

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        if exc.status_code == 404:
            return HTMLResponse(error_page(404, cfg), status_code=404)
        return HTMLResponse(error_page(exc.status_code, cfg), status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def server_error(request: Request, exc: Exception) -> Response:
        # The type, the path without its query (a callback's code) and the frames, but not the
        # exception's message: a driver or client error can quote a URL or a credential.
        frames = "".join(traceback.format_tb(exc.__traceback__))
        log.error(
            "Unhandled %s on %s %s\n%s",
            type(exc).__name__,
            request.method,
            request.url.path,
            frames,
        )
        return HTMLResponse(error_page(500, cfg), status_code=500)

    return app


app = create_app()
