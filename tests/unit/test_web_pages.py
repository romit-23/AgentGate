"""The public website (web/app.py): pages, headers, video and captions, facts, isolation."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from web import content
from web.app import CSP, PAGES, create_app
from web.settings import WebSettings

ROOT = Path(__file__).resolve().parents[2]
SITE = "https://agentgate.example.dev"
_LINK = re.compile(r'\b(?:href|src)="([^"]*)"')
_ID = re.compile(r'\bid="([^"]+)"')


@pytest.fixture
def client() -> TestClient:
    settings = WebSettings(_env_file=None, web_site_url=SITE, web_demo_url="/demo/")
    return TestClient(create_app(settings), raise_server_exceptions=False)


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.path)
def test_every_page_renders_with_its_title_and_headers(client: TestClient, page: object) -> None:
    path = page.path  # type: ignore[attr-defined]
    r = client.get(path)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert r.headers["content-security-policy"] == CSP
    assert r.headers["x-frame-options"] == "DENY"
    assert f"<title>{page.title}</title>".replace("&", "&amp;") in r.text  # type: ignore[attr-defined]
    assert f'<link rel="canonical" href="{SITE}{path}">' in r.text
    assert ('name="robots" content="noindex"' in r.text) is not page.indexed  # type: ignore[attr-defined]
    assert "<script>" not in r.text and " style=" not in r.text  # nothing the CSP would block
    assert client.head(path).status_code == 200


def test_csp_allows_the_self_hosted_fonts_video_and_captions() -> None:
    for directive in ("font-src 'self'", "media-src 'self'", "script-src 'self'"):
        assert directive in CSP
    assert "unsafe-inline" not in CSP
    # The only other origin: GitHub avatars, as images, on the account pages.
    assert re.findall(r"https?://[^ ;]+", CSP) == ["https://avatars.githubusercontent.com"]
    assert "img-src 'self' data: https://avatars.githubusercontent.com;" in CSP


def test_homepage_serves_the_video_with_captions_and_poster(client: TestClient) -> None:
    html = client.get("/").text
    assert '<source src="/static/media/agentgate-demo.mp4" type="video/mp4">' in html
    assert re.search(r'<track kind="captions" src="/static/media/agentgate-demo.en.vtt"', html)
    assert 'poster="/static/img/poster.webp"' in html
    r = client.get("/static/media/agentgate-demo.mp4", headers={"Range": "bytes=0-15"})
    assert r.status_code == 206 and r.headers["content-type"] == "video/mp4"
    vtt = client.get("/static/media/agentgate-demo.en.vtt")
    assert vtt.status_code == 200 and vtt.text.startswith("WEBVTT")
    assert client.get("/static/img/poster.webp").status_code == 200


def test_auth_pages_are_disabled_until_accounts_ship(client: TestClient) -> None:
    for path in ("/signin", "/signup"):
        html = client.get(path).text
        assert "disabled" in html and "Coming soon" in html.replace("COMING SOON", "Coming soon")
        assert "<form" not in html


def test_upload_lines_are_hidden_until_accounts_ship(client: TestClient) -> None:
    html = client.get("/").text
    assert "dashboard-url" not in html and "id-token: write" not in html


def test_internal_links_and_anchors_resolve(client: TestClient) -> None:
    pages = {p.path: client.get(p.path).text for p in PAGES}
    for path, html in pages.items():
        for raw in _LINK.findall(html):
            parts = urlsplit(raw)
            if parts.scheme or raw.startswith("//") or parts.path.startswith("/demo/"):
                continue  # external, or the dashboard snapshot (checked by the export)
            target = parts.path or path
            r = client.get(target)
            assert r.status_code in (200, 206), f"{path}: {raw} -> {r.status_code}"
            if parts.fragment:
                assert parts.fragment in _ID.findall(r.text), f"{path}: {raw} has no target"


def test_unknown_path_is_a_404_page(client: TestClient) -> None:
    r = client.get("/nope")
    assert r.status_code == 404
    assert "Page not found" in r.text and 'content="noindex"' in r.text
    assert r.headers["content-security-policy"] == CSP


def test_robots_sitemap_and_favicon(client: TestClient) -> None:
    assert client.get("/robots.txt").text.endswith(f"Sitemap: {SITE}/sitemap.xml\n")
    sitemap = client.get("/sitemap.xml").text
    assert re.findall(r"<loc>([^<]+)</loc>", sitemap) == [
        f"{SITE}{p.path}" for p in PAGES if p.indexed
    ]
    assert f"{SITE}/signin" not in sitemap
    assert client.get("/favicon.ico").headers["content-type"] == "image/x-icon"


def test_site_url_must_be_https_or_localhost() -> None:
    assert (
        WebSettings(_env_file=None, web_site_url="https://a.dev/").web_site_url == "https://a.dev"
    )
    with pytest.raises(ValueError):
        WebSettings(_env_file=None, web_site_url="http://a.dev")


@pytest.mark.parametrize(
    "url", ["https://a.dev", "https://a.dev:8443", "http://localhost:8001", "http://127.0.0.1:8001"]
)
def test_origin_settings_accept_origins(url: str) -> None:
    cfg = WebSettings(_env_file=None, web_site_url=url, web_app_url=url)
    assert cfg.web_site_url == cfg.web_app_url == url


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost.evil.com",  # passed the old prefix check
        "http://127.0.0.1.evil.com",
        "http://a.dev",
        "ftp://a.dev",
        "https://",
        "https://a.dev/app",  # a path never equals a browser's Origin header
        "https://a.dev?x=1",
        "https://a.dev#top",
        "https://user@a.dev",
        "https://a.dev:99999",
    ],
)
def test_origin_settings_reject_anything_else(url: str) -> None:
    with pytest.raises(ValueError):
        WebSettings(_env_file=None, web_site_url=url)
    with pytest.raises(ValueError):
        WebSettings(_env_file=None, web_app_url=url)


@pytest.mark.parametrize("days", [0, -1, 91])
def test_session_length_is_bounded(days: int) -> None:
    with pytest.raises(ValueError):
        WebSettings(_env_file=None, web_session_days=days)


def test_pr7_figures_match_the_run_report() -> None:
    """The homepage's PR #7 table is the comment CI posted (docs/benchmarks/runs/...M6...)."""
    report = (ROOT / "docs/benchmarks/runs/2026-11-29-M6-pr-validation.md").read_text()
    assert f"candidate {content.PR7['blocked_sha']} vs baseline {content.PR7['baseline_sha']}" in (
        report
    )
    for row in content.PR7_ROWS:
        line = next(x for x in report.splitlines() if x.startswith(f"| {row.metric} "))
        cells = [c.strip() for c in line.strip("|").split("|")]
        assert cells[1:5] == [row.baseline, row.candidate, row.delta_text, row.ci_text], row.metric
        assert cells[5].lower() == row.verdict


def test_proof_figures_match_the_readme() -> None:
    readme = (ROOT / "README.md").read_text()
    p = content.PROOF
    assert f"**{p['aa_blocked']} of {p['aa_trials']}** trials blocked" in readme
    assert f"**{p['planted_caught']} of {p['planted_total']}** blocked" in readme


def test_web_does_not_import_the_agent_stack() -> None:
    """ADR 0014: the website runs as a small serverless function, without the agent."""
    code = (
        "import sys, web.app, web.export, web.migrate, web.tools.captions; "
        "print(sorted({m.split('.')[0] for m in sys.modules}))"
    )
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    loaded = set(out.strip().strip("[]").replace("'", "").split(", "))
    assert not loaded & {"agents", "agentgate", "langgraph", "litellm", "deepeval"}


def test_hls_version_is_complete_and_listed_first(client: TestClient) -> None:
    """Safari plays the HLS copy: Cloudflare Pages has no range requests for the mp4."""
    html = client.get("/").text
    assert html.index("/static/media/hls/agentgate-demo.m3u8") < html.index("agentgate-demo.mp4")
    playlist = client.get("/static/media/hls/agentgate-demo.m3u8")
    assert playlist.status_code == 200 and playlist.text.startswith("#EXTM3U")
    assert "#EXT-X-ENDLIST" in playlist.text
    segments = [x for x in playlist.text.splitlines() if x and not x.startswith("#")]
    assert len(segments) >= 10
    hls = ROOT / "web/static/media/hls"
    assert {p.name for p in hls.iterdir()} == {"agentgate-demo.m3u8", *segments}
    durations = [
        float(x[8:].rstrip(",")) for x in playlist.text.splitlines() if x.startswith("#EXTINF:")
    ]
    assert 125 < sum(durations) < 131  # the 2:09 video


def test_hsts_only_when_served_over_https() -> None:
    local = TestClient(create_app(WebSettings(_env_file=None)))
    assert "strict-transport-security" not in local.get("/").headers
    live = TestClient(create_app(WebSettings(_env_file=None, web_site_url=SITE)))
    assert live.get("/").headers["strict-transport-security"] == "max-age=63072000"
