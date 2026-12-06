"""The public website (ADR 0014): homepage, sign-in and sign-up pages, legal drafts.

    uv run uvicorn web.app:app --port 8001

Phase 1 is public pages only. They're exported as static files for Cloudflare Pages
(`web/export.py`); this app serves the same pages for local development and is the export's
source. It must never import the agent stack (LangGraph, LiteLLM, `agents/`): the dynamic part
will run as a small serverless function (Vercel Hobby).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.headers import SecurityHeaders
from web import content
from web.settings import WebSettings

HERE = Path(__file__).resolve().parent
STATIC_DIR = HERE / "static"
TRANSCRIPT_FILE = HERE / "tools" / "data" / "vo-full.json"

# The dashboard's policy, plus self-hosted fonts and the demo video. Nothing inline, no CDN.
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; media-src 'self'; connect-src 'self'; manifest-src 'self'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)

env = Environment(
    loader=FileSystemLoader(HERE / "templates"),
    autoescape=select_autoescape(["html", "xml"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


@dataclass(frozen=True)
class Page:
    path: str
    template: str
    title: str
    description: str
    indexed: bool = True  # in the sitemap, and no `noindex`
    motion: bool = False  # loads GSAP
    variant: str = ""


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


@lru_cache(maxsize=1)
def transcript() -> tuple[str, ...]:
    """The video's voiceover, one paragraph per scene (the same text as the captions)."""
    return tuple(str(x["text"]) for x in json.loads(TRANSCRIPT_FILE.read_text()))


def render(page: Page, settings: WebSettings, **extra: Any) -> str:
    site = settings.web_site_url
    return env.get_template(page.template).render(
        page=page,
        site_url=site,
        canonical=site + page.path,
        demo_url=settings.web_demo_url,
        accounts_live=False,  # phase 2
        links=content.LINKS,
        c=content,
        transcript=transcript(),
        **extra,
    )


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


def create_app(settings: WebSettings | None = None) -> FastAPI:
    cfg = settings or WebSettings()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.web_settings = cfg
    app.add_middleware(SecurityHeaders, csp=CSP, docs_csp=CSP)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    def page_route(page: Page) -> None:
        async def handler() -> HTMLResponse:
            return HTMLResponse(render(page, cfg))

        app.add_api_route(page.path, handler, methods=["GET", "HEAD"], include_in_schema=False)

    for page in PAGES:
        page_route(page)

    @app.get("/robots.txt", include_in_schema=False)
    async def robots_txt() -> PlainTextResponse:
        return PlainTextResponse(robots(cfg))

    @app.get("/sitemap.xml", include_in_schema=False)
    async def sitemap_xml() -> Response:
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
        return HTMLResponse(error_page(500, cfg), status_code=500)

    return app


app = create_app()
