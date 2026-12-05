"""The static export of the dashboard (app/export_site.py): complete, no broken links, no HTMX."""

from __future__ import annotations

import asyncio
import posixpath
import re
from pathlib import Path

import psycopg
import pytest

from app.export_site import SiteError, headers_file, main, render_site, target, write_site
from app.headers import CSP
from tests.unit.test_api import DECISION_ID, RUN_ID
from tests.unit.test_dashboard import HOSTILE, DashReader

NOTE = "Static snapshot, exported in a test."
_URL = re.compile(r'\b(?:href|src)="([^"]*)"')


async def _export(tmp_path: Path, reader: DashReader | None = None) -> Path:
    out = tmp_path / "site"
    site = await render_site(reader or DashReader(), success_threshold=0.7, note=NOTE)
    write_site(site, out)
    return out


def _broken_links(out: Path) -> list[tuple[str, str]]:
    broken = []
    for page in out.rglob("*.html"):
        rel = page.relative_to(out).as_posix()
        if rel == "404.html":  # served at any path, so its links are absolute
            continue
        for url in _URL.findall(page.read_text(encoding="utf-8")):
            if url.startswith(("https://", "http://", "#")):
                continue
            resolved = posixpath.normpath(posixpath.join(posixpath.dirname(rel), url))
            if url.startswith("/") or not (out / resolved).is_file():
                broken.append((rel, url))
    return broken


async def test_exports_every_linked_page_with_relative_links(tmp_path: Path) -> None:
    out = await _export(tmp_path)
    for rel in (
        "index.html",
        "versions/2.html",  # DashReader has 45 versions: three pages of 20
        "versions/3.html",
        f"runs/{RUN_ID}.html",
        f"api/runs/{RUN_ID}.json",
        f"api/decisions/{DECISION_ID}.json",
        "api/versions.json",
        "static/style.css",
        "404.html",
        "_headers",
    ):
        assert (out / rel).is_file(), rel
    assert _broken_links(out) == []
    for page in out.rglob("*.html"):
        html = page.read_text(encoding="utf-8")
        assert NOTE in html, page
        assert "hx-get" not in html and "hx-push-url" not in html, page


async def test_run_page_links_back_and_to_its_decision(tmp_path: Path) -> None:
    html = (await _export(tmp_path) / "runs" / f"{RUN_ID}.html").read_text(encoding="utf-8")
    assert 'href="../index.html"' in html
    assert f'href="../api/decisions/{DECISION_ID}.json"' in html
    assert 'href="../static/style.css"' in html


async def test_user_text_stays_escaped(tmp_path: Path) -> None:
    html = (await _export(tmp_path) / "index.html").read_text(encoding="utf-8")
    assert HOSTILE not in html
    assert "&lt;script&gt;" in html


async def test_no_langfuse_links_even_when_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LANGFUSE_PROJECT_ID", "proj")
    out = await _export(tmp_path)
    assert not any("langfuse" in p.read_text(encoding="utf-8") for p in out.rglob("*.html"))


async def test_a_failing_read_stops_the_export(tmp_path: Path) -> None:
    with pytest.raises(SiteError, match="503"):
        await _export(tmp_path, DashReader(fail=psycopg.OperationalError("down")))


async def test_the_output_folder_is_replaced(tmp_path: Path) -> None:
    stale = tmp_path / "site" / "runs" / "gone.html"
    stale.parent.mkdir(parents=True)
    stale.write_text("old")
    await _export(tmp_path)
    assert not stale.exists()


def test_404_links_use_the_base_path(tmp_path: Path) -> None:
    site = asyncio.run(
        render_site(DashReader(), success_threshold=0.7, note=NOTE, base_path="/AgentGate/")
    )
    html = site.files["404.html"]
    assert 'href="/AgentGate/index.html"' in html
    assert 'href="/AgentGate/static/style.css"' in html


@pytest.mark.parametrize(
    ("path", "file"),
    [
        ("/", "index.html"),
        ("/?offset=0", "index.html"),
        ("/?offset=40", "versions/3.html"),
        (f"/runs/{RUN_ID}", f"runs/{RUN_ID}.html"),
        (f"/api/decisions/{DECISION_ID}", f"api/decisions/{DECISION_ID}.json"),
        ("/static/vendor/htmx-2.0.11.min.js", "static/vendor/htmx-2.0.11.min.js"),
        ("/docs", "api/versions.json"),
    ],
)
def test_target(path: str, file: str) -> None:
    assert target(path) == file


@pytest.mark.parametrize(
    "path", ["/v1/chat", "/?offset=7", "/runs/not-a-uuid", "/static/../app/main.py", "/health"]
)
def test_links_without_a_static_page_are_refused(path: str) -> None:
    with pytest.raises(SiteError):
        target(path)


def test_headers_file_carries_the_csp() -> None:
    text = headers_file()
    assert text.startswith("/*\n")
    assert f"content-security-policy: {CSP}" in text
    assert "x-frame-options: DENY" in text


def test_missing_config_exits_2(tmp_path: Path) -> None:
    assert main(["--out", str(tmp_path / "s"), "--config", str(tmp_path / "nope.yaml")]) == 2
