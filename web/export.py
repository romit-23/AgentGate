"""Export the public website as static files for Cloudflare Pages (ADR 0014, phase 1).

    WEB_SITE_URL=https://agentgate.pages.dev uv run python -m web.export --out web-site \\
        [--demo site]

The pages are rendered from the same templates `web.app` serves, then written as files Pages
serves at clean URLs (`signin.html` at `/signin`). `_headers` carries the website's security
headers and CSP, `404.html` the not-found page. `--demo DIR` copies a dashboard snapshot (made
with `make site BASE_PATH=/demo`) to `demo/`, where the nav's "Demo dashboard" link points by
default; without it, `WEB_DEMO_URL` must be an absolute URL to a dashboard hosted elsewhere.

Every internal link and `#anchor` in the output must resolve to a file, or the export stops:
the site never ships a broken link. Canonical URLs, the sitemap and the social-card image need
the real address, so `WEB_SITE_URL` can't be localhost here.
"""

from __future__ import annotations

import argparse
import posixpath
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

from app.headers import HEADERS
from web.app import CSP, PAGES, STATIC_DIR, error_page, render, robots, sitemap
from web.settings import WebSettings

_LINK = re.compile(r'\b(?:href|src)="([^"]*)"')
_ID = re.compile(r'\bid="([^"]+)"')
_EXTERNAL = ("http://", "https://", "mailto:", "data:")
# Font, vendor and media files only change with a commit; cache them for a day.
_CACHED = ("/static/fonts/*", "/static/vendor/*", "/static/media/*")


class ExportError(RuntimeError):
    """The site can't be exported without a broken link or a wrong address."""


def page_file(path: str) -> str:
    """The file a page path is written to, relative to the site root."""
    return "index.html" if path == "/" else path.strip("/") + ".html"


def headers_file() -> str:
    """Cloudflare Pages' `_headers`: the website's security headers on every file."""
    lines = ["/*"]
    lines += [f"  {k.decode()}: {v.decode()}" for k, v in HEADERS.items()]
    lines.append(f"  content-security-policy: {CSP}")
    for pattern in _CACHED:
        lines += ["", pattern, "  cache-control: public, max-age=86400"]
    # Pages guesses these types from the extension; `.ts` could read as TypeScript.
    lines += ["", "/static/media/hls/*.m3u8", "  content-type: application/vnd.apple.mpegurl"]
    lines += ["", "/static/media/hls/*.ts", "  content-type: video/mp2t"]
    return "\n".join(lines) + "\n"


def resolve(out: Path, link_path: str) -> Path | None:
    """The file Cloudflare Pages serves for a root-relative path, or None."""
    rel = link_path.lstrip("/")
    candidates = (
        [out / rel / "index.html"]
        if rel == "" or rel.endswith("/")
        else [out / rel, out / f"{rel}.html", out / rel / "index.html"]
    )
    return next((c for c in candidates if c.is_file()), None)


def check_links(out: Path) -> list[str]:
    """Every internal href/src (and #anchor) in the site's HTML that doesn't resolve."""
    broken: list[str] = []
    ids: dict[Path, set[str]] = {}

    def ids_in(f: Path) -> set[str]:
        if f not in ids:
            ids[f] = set(_ID.findall(f.read_text(encoding="utf-8")))
        return ids[f]

    for html in sorted(out.rglob("*.html")):
        here = "/" + html.relative_to(out).as_posix()
        for raw in _LINK.findall(html.read_text(encoding="utf-8")):
            if not raw or raw.startswith(_EXTERNAL) or raw.startswith("//"):
                continue
            parts = urlsplit(raw)
            if parts.path:
                joined = posixpath.normpath(posixpath.join(posixpath.dirname(here), parts.path))
                path = joined + ("/" if parts.path.endswith("/") and joined != "/" else "")
                target = resolve(out, path)
            else:
                target = html  # "#anchor" on the same page
            if target is None:
                broken.append(f"{here}: {raw}")
            elif (
                parts.fragment and target.suffix == ".html" and parts.fragment not in ids_in(target)
            ):
                broken.append(f"{here}: {raw} (no id {parts.fragment!r})")
    return broken


def export(out: Path, settings: WebSettings, demo: Path | None = None) -> list[str]:
    """Write the site to `out` (emptied first). Returns the files written, relative to `out`."""
    host = urlsplit(settings.web_site_url).hostname or ""
    if host in ("localhost", "127.0.0.1"):
        raise ExportError("set WEB_SITE_URL to the site's public https address")
    if settings.web_demo_url.startswith("/") and demo is None:
        raise ExportError(
            f"WEB_DEMO_URL is {settings.web_demo_url!r}: pass --demo DIR (a dashboard snapshot) "
            "or set it to the hosted dashboard's https address"
        )
    if demo is not None and not (demo / "index.html").is_file():
        raise ExportError(f"{demo} has no index.html; make it with `make site BASE_PATH=/demo`")

    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    shutil.copytree(STATIC_DIR, out / "static")
    if demo is not None:
        shutil.copytree(demo, out / "demo", ignore=shutil.ignore_patterns("_headers"))

    files = {page_file(p.path): render(p, settings) for p in PAGES}
    files["404.html"] = error_page(404, settings)
    files["robots.txt"] = robots(settings)
    files["sitemap.xml"] = sitemap(settings)
    files["_headers"] = headers_file()
    for name, text in files.items():
        (out / name).write_text(text, encoding="utf-8")
    shutil.copyfile(STATIC_DIR / "img" / "favicon.ico", out / "favicon.ico")

    if broken := check_links(out):
        raise ExportError("broken internal links:\n  " + "\n  ".join(broken))
    return sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--out", type=Path, default=Path("web-site"), help="output folder (emptied)"
    )
    parser.add_argument("--demo", type=Path, help="a dashboard snapshot to serve at /demo/")
    args = parser.parse_args(argv)
    try:
        written = export(args.out, WebSettings(), args.demo)
    except ExportError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"wrote {len(written)} files to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
