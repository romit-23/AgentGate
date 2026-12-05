"""Export the dashboard as a static site: plain files any static host can serve for free.

    uv run python -m app.export_site --out site

The stored results don't change between gate runs, so a snapshot shows exactly what the live
dashboard would. The pages are the live ones: each is fetched from the dashboard's own routes
in-process (same templates, same reads, same bootstrap intervals) and its links are rewritten
to relative file paths, so the site works from any base path (Cloudflare Pages, GitHub Pages,
a folder opened locally). Pages the site links to are followed until none is left; a link with
no static equivalent, or a page that fails, stops the export, so the output has no broken
internal links.

What changes from the live dashboard:
- the version history is split into files of the same size (`versions/2.html`, ...) and HTMX
  paging is replaced by plain links;
- the JSON read API becomes files: `api/versions.json` (every version), `api/runs/<id>.json`
  for each exported run, `api/decisions/<id>.json` for each linked decision. The nav's "API"
  link points at `api/versions.json` (there is no Swagger UI);
- no Langfuse trace links (they need a login);
- each page says it is a snapshot, with the export date and commit;
- `_headers` carries the live app's security headers for Cloudflare Pages (other hosts ignore
  it), `404.html` is the not-found page.

Reads only: it never migrates or writes, so the read-only dashboard role is enough.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import posixpath
import re
import shutil
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI
from psycopg_pool import AsyncConnectionPool

from agentgate.config import ConfigError, load_config
from agentgate.provenance import git_sha
from agentgate.reads import MAX_PAGE, PostgresReader, Reader
from agentgate.settings import GateSettings
from app.headers import CSP, HEADERS
from app.routes import api, dashboard
from app.settings import AppSettings

STATIC_DIR = Path(__file__).resolve().parent / "static"
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_LINK = re.compile(r'\b(href|src)="(/(?!/)[^"]*)"')
_HTMX_ATTR = re.compile(r'\s+hx-(?:get|target|swap|push-url)="[^"]*"')
_MAIN = '<main class="wrap">'


class SiteError(RuntimeError):
    """The site can't be exported without a broken or missing page."""


def target(path: str) -> str:
    """The file a dashboard path is exported to, relative to the site root."""
    if path in ("/", "/?offset=0"):
        return "index.html"
    if m := re.fullmatch(r"/\?offset=(\d+)", path):
        offset = int(m.group(1))
        if offset % dashboard.PAGE_SIZE:
            raise SiteError(f"history offset {offset} isn't a page boundary")
        return f"versions/{offset // dashboard.PAGE_SIZE + 1}.html"
    if m := re.fullmatch(rf"/runs/({_UUID})", path):
        return f"runs/{m.group(1)}.html"
    if m := re.fullmatch(rf"/api/(runs|decisions)/({_UUID})", path):
        return f"api/{m.group(1)}/{m.group(2)}.json"
    if path.startswith("/static/") and ".." not in path:
        return path.lstrip("/")
    if path == "/docs":
        return "api/versions.json"
    raise SiteError(f"no static equivalent for the link {path!r}")


def _relative(to: str, page: str) -> str:
    return posixpath.relpath(to, posixpath.dirname(page) or ".")


def _with_banner(html: str, page: str, banner: str) -> str:
    if _MAIN not in html:
        raise SiteError(f"{page}: no <main> to put the snapshot notice in")
    return html.replace(_MAIN, f"{_MAIN}\n    {banner}", 1)


def rewrite(html: str, page: str, banner: str) -> tuple[str, list[str]]:
    """Relative links, no HTMX paging, the snapshot banner; and the internal paths linked."""
    linked: list[str] = []

    def link(m: re.Match[str]) -> str:
        path = m.group(2)
        linked.append(path)
        return f'{m.group(1)}="{_relative(target(path), page)}"'

    html = _LINK.sub(link, _HTMX_ATTR.sub("", html))
    return _with_banner(html, page, banner), linked


def headers_file() -> str:
    """Cloudflare Pages' `_headers`: the live app's security headers on every file."""
    lines = ["/*"]
    lines += [f"  {k.decode()}: {v.decode()}" for k, v in HEADERS.items()]
    lines.append(f"  content-security-policy: {CSP}")
    return "\n".join(lines) + "\n"


def site_app(reader: Reader, *, success_threshold: float) -> FastAPI:
    """The dashboard's pages and read API over `reader`, with nothing else mounted."""
    app = FastAPI()
    app.state.reader = reader
    app.state.success_threshold = success_threshold
    # No Langfuse links: they need a login. Init values beat the environment and .env.
    app.state.app_settings = AppSettings(
        _env_file=None, agentgate_serve_agent=False, langfuse_project_id=None
    )
    app.include_router(api.router)
    app.include_router(dashboard.router)
    return app


@dataclass
class Site:
    """The exported files (path relative to the site root -> text), before they're written."""

    files: dict[str, str] = field(default_factory=dict)
    pages: list[str] = field(default_factory=list)
    runs: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    versions: int = 0


def _json(body: Any) -> str:
    return json.dumps(body, indent=2, ensure_ascii=False) + "\n"


async def render_site(
    reader: Reader, *, success_threshold: float, note: str, base_path: str = "/"
) -> Site:
    """Every page reachable from the version history, plus the JSON files, in memory. `note` is
    the snapshot notice; `base_path` is where the site is served, used only by 404.html (which
    is served at any path, so its links can't be relative)."""
    banner = f'<p class="small muted">{note}</p>'
    site = Site()
    app = site_app(reader, success_threshold=success_threshold)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://site") as client:

        async def get(path: str) -> httpx.Response:
            response = await client.get(path)
            if response.status_code != 200:
                raise SiteError(f"{path} answered {response.status_code}")
            return response

        queue, seen = ["/"], {"/"}
        while queue:
            path = queue.pop(0)
            rel = target(path)
            if rel.endswith(".json"):
                site.files[rel] = _json((await get(path)).json())
                (site.decisions if "/decisions/" in path else site.runs).append(rel)
                continue
            html, linked = rewrite((await get(path)).text, rel, banner)
            site.files[rel] = html
            site.pages.append(rel)
            if path.startswith("/runs/"):  # each run page gets its JSON too
                linked.append(path.replace("/runs/", "/api/runs/", 1))
            for p in linked:
                p = "/" if p == "/?offset=0" else p
                if p not in seen and not p.startswith("/static/") and p != "/docs":
                    seen.add(p)
                    queue.append(p)

        items: list[Any] = []
        while True:
            page = (await get(f"/api/versions?limit={MAX_PAGE}&offset={len(items)}")).json()
            items += page["items"]
            if not page["items"] or len(items) >= page["total"]:
                break
        n = len(items)
        site.files["api/versions.json"] = _json(
            {"items": items, "total": n, "limit": n, "offset": 0}
        )
        site.versions = n

    root = "/" + base_path.strip("/") + "/" if base_path.strip("/") else "/"
    not_found = dashboard.env.get_template("error.html").render(
        status=404, heading="Page not found", message="This snapshot has no page at that address."
    )
    not_found = _LINK.sub(lambda m: f'{m.group(1)}="{root}{target(m.group(2))}"', not_found)
    site.files["404.html"] = _with_banner(not_found, "404.html", banner)
    site.files["_headers"] = headers_file()
    site.files[".nojekyll"] = ""
    return site


def write_site(site: Site, out: Path) -> None:
    """Replace `out` with the site and the dashboard's static files."""
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(STATIC_DIR, out / "static")
    for rel, text in site.files.items():
        dest = out / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")


@asynccontextmanager
async def read_only(database_url: str) -> AsyncIterator[Reader]:
    pool = AsyncConnectionPool(database_url, min_size=0, max_size=4, open=False)
    await pool.open()
    try:
        yield PostgresReader(pool)
    finally:
        await pool.close()


def _commit() -> str:
    sha = git_sha(Path.cwd())
    return (
        sha
        if sha == "unknown"
        else sha[:12] + (" (with uncommitted changes)" if sha.endswith("-dirty") else "")
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.export_site",
        description="Export the dashboard as a static site (reads the database only).",
    )
    parser.add_argument("--out", type=Path, default=Path("site"), help="output folder (emptied)")
    parser.add_argument("--config", type=Path, default=Path("agentgate.yaml"))
    parser.add_argument("--base-path", default="/", help="where the site is served, for 404.html")
    args = parser.parse_args(argv)

    settings = GateSettings()
    try:
        threshold = load_config(args.config, settings=settings).scoring.success_threshold
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    today = datetime.now(UTC).date().isoformat()
    note = (
        f"Static snapshot of the stored results, exported {today} from commit {_commit()}. "
        "It doesn't update: new gate runs appear after the next export."
    )

    async def go() -> Site:
        async with read_only(settings.database_url.get_secret_value()) as reader:
            return await render_site(
                reader, success_threshold=threshold, note=note, base_path=args.base_path
            )

    try:
        done = asyncio.run(go())
    except SiteError as exc:
        print(f"export failed: {exc}", file=sys.stderr)
        return 1
    write_site(done, args.out)
    print(
        f"{args.out}: {len(done.pages)} pages, {done.versions} versions, "
        f"{len(done.runs)} runs and {len(done.decisions)} decisions as JSON"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
