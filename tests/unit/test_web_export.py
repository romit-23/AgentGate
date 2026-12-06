"""The website's static export for Cloudflare Pages (web/export.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from web.app import CSP
from web.export import ExportError, check_links, export, headers_file, main, page_file
from web.settings import WebSettings

SITE = "https://agentgate.example.dev"


def _settings(demo_url: str = "/demo/", site: str = SITE) -> WebSettings:
    return WebSettings(_env_file=None, web_site_url=site, web_demo_url=demo_url)


def _demo(tmp_path: Path) -> Path:
    """A minimal dashboard snapshot, exported for /demo (relative links, absolute in 404)."""
    demo = tmp_path / "snapshot"
    (demo / "static").mkdir(parents=True)
    (demo / "static" / "style.css").write_text("body{}")
    (demo / "index.html").write_text('<link href="static/style.css"><a href="runs.html">r</a>')
    (demo / "runs.html").write_text('<a href="index.html">back</a>')
    (demo / "404.html").write_text('<link href="/demo/static/style.css">')
    (demo / "_headers").write_text("/*\n  x: y\n")
    return demo


def test_page_file() -> None:
    assert page_file("/") == "index.html"
    assert page_file("/signin") == "signin.html"


def test_export_writes_every_page_and_the_pages_files(tmp_path: Path) -> None:
    out = tmp_path / "out"
    written = export(out, _settings(), _demo(tmp_path))
    for name in (
        "index.html",
        "signin.html",
        "signup.html",
        "privacy.html",
        "terms.html",
        "404.html",
        "robots.txt",
        "sitemap.xml",
        "_headers",
        "favicon.ico",
        "static/media/agentgate-demo.mp4",
        "static/media/agentgate-demo.en.vtt",
        "demo/index.html",
        "demo/404.html",
    ):
        assert name in written, name
    assert "demo/_headers" not in written  # Pages reads only the root one
    assert f'href="{SITE}/"' in (out / "index.html").read_text()
    assert "Page not found" in (out / "404.html").read_text()


def test_headers_file_carries_the_website_csp() -> None:
    text = headers_file()
    assert text.startswith("/*\n")
    assert f"  content-security-policy: {CSP}\n" in text
    assert "  x-frame-options: DENY\n" in text
    assert "/static/media/*\n  cache-control: public, max-age=86400" in text
    assert "/static/media/hls/*.ts\n  content-type: video/mp2t" in text


def test_export_needs_the_public_address(tmp_path: Path) -> None:
    with pytest.raises(ExportError, match="WEB_SITE_URL"):
        export(tmp_path / "out", _settings(site="http://localhost:8001"), _demo(tmp_path))


def test_export_needs_a_demo_or_an_absolute_demo_url(tmp_path: Path) -> None:
    with pytest.raises(ExportError, match="--demo"):
        export(tmp_path / "out", _settings(), None)
    with pytest.raises(ExportError, match="no index.html"):
        export(tmp_path / "out", _settings(), tmp_path)
    written = export(tmp_path / "out", _settings("https://dash.example.dev/"), None)
    assert not any(f.startswith("demo/") for f in written)


def test_export_stops_on_a_broken_link(tmp_path: Path) -> None:
    demo = _demo(tmp_path)
    (demo / "404.html").write_text('<link href="/static/style.css">')  # exported for "/"
    with pytest.raises(ExportError, match="/demo/404.html: /static/style.css"):
        export(tmp_path / "out", _settings(), demo)


def test_check_links_resolves_clean_urls_and_anchors(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text(
        '<a href="/signin">a</a><a href="/#how">b</a><a href="#top">c</a>'
        '<a href="https://x.dev/y">d</a><h2 id="how"></h2><div id="top"></div>'
    )
    (tmp_path / "signin.html").write_text('<a href="/#gone">x</a><a href="/nope">y</a>')
    assert check_links(tmp_path) == [
        "/signin.html: /#gone (no id 'gone')",
        "/signin.html: /nope",
    ]


def test_main_reports_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WEB_SITE_URL", "http://localhost:8001")
    assert main(["--out", str(tmp_path / "out")]) == 1
    monkeypatch.setenv("WEB_SITE_URL", SITE)
    monkeypatch.setenv("WEB_DEMO_URL", "https://dash.example.dev/")
    assert main(["--out", str(tmp_path / "out")]) == 0
