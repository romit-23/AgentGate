"""Per-repository dashboards (web/dashboards.py, web/charts.py): who sees which repository, and
what the pages show. GitHub and Postgres are fakes (tests/unit/web_fakes.py); no network.

Two users share one store: alice can access octo-org/agent and octo-org/other through
installation 77; bob can access rival/secret through installation 88. The isolation tests try
every dashboard URL as each one, with the other's names and decision ids.
"""

from __future__ import annotations

import asyncio
import copy
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentgate.upload import build_payload
from tests.unit.upload_samples import demo_decision
from tests.unit.web_fakes import FakeGitHub, MemoryStore
from web import charts
from web.accounts import OAUTH_COOKIE, SESSION_COOKIE
from web.app import create_app
from web.dashboards import checklist, github_links, repo_path, valid_name
from web.github import GitHubUser, Grant
from web.settings import WebSettings
from web.store import (
    ACCESS_TTL,
    GateResult,
    HistoryRow,
    Installation,
    Repo,
    RepoCard,
    StoredDecision,
    UploadLimits,
    token_hash,
)

APP = "https://app.example.dev"
SITE = "https://site.example.dev"
INSTALL, RIVAL_INSTALL = 77, 88
AGENT, OTHER, SECRET = 1001, 1002, 2001
ALICE = [Grant(AGENT, INSTALL), Grant(OTHER, INSTALL)]
BOB = [Grant(SECRET, RIVAL_INSTALL)]


def _settings() -> WebSettings:
    return WebSettings(
        _env_file=None,
        web_site_url=SITE,
        web_app_url=APP,
        web_database_url=SecretStr("postgresql://unused"),
        github_app_client_id="Iv23li-client",
        github_app_client_secret=SecretStr("not-a-real-secret"),
        github_app_slug="agentgate-test",
    )


@cache
def _payload() -> dict[str, Any]:
    report, runs = demo_decision("top-k-1")
    return build_payload(report, runs, pr_number=1, head_sha="c" * 40)


def result(
    rid: int,
    pr: int,
    *,
    verdict: str = "block",
    days_ago: float = 0,
    run_id: str | None = "42",
) -> GateResult:
    """A real uploaded decision (the demo bundle's), under a new id."""
    payload = copy.deepcopy(_payload())
    report = payload["report"]
    report["decision_id"] = str(uuid4())
    report["verdict"]["verdict"] = verdict
    return GateResult(
        repository_id=rid,
        decision_id=UUID(report["decision_id"]),
        pr_number=pr,
        head_sha="c" * 40,
        base_sha="b" * 40,
        run_url=None,
        verdict=verdict,
        decided_at=datetime.now(UTC) - timedelta(days=days_ago),
        report=report,
        runs=payload["runs"],
        event_name="pull_request",
        run_id=run_id,
    )


def save(store: MemoryStore, *results: GateResult) -> None:
    for r in results:
        assert asyncio.run(store.save_result(r, UploadLimits())) == "stored"


@pytest.fixture
def store() -> MemoryStore:
    s = MemoryStore()

    async def fill() -> None:
        await s.save_installation(
            Installation(INSTALL, 4242, "octo-org", "Organization"),
            [Repo(AGENT, "octo-org/agent", True), Repo(OTHER, "octo-org/other", False)],
        )
        await s.save_installation(
            Installation(RIVAL_INSTALL, 9, "rival", "User"), [Repo(SECRET, "rival/secret", True)]
        )

    asyncio.run(fill())
    save(s, result(AGENT, 3, verdict="pass", days_ago=2), result(AGENT, 4, verdict="block"))
    save(s, result(SECRET, 9, verdict="block", days_ago=1))
    return s


def sign_in(
    store: MemoryStore, grants: list[Grant] | None, login: str, gid: int
) -> tuple[TestClient, FakeGitHub]:
    """A browser signed in as `login`, GitHub listing `grants` (None: the listing fails)."""
    gh = FakeGitHub(who=GitHubUser(gid, login, None), grants=grants or [])
    gh.fail_repos = grants is None
    client = TestClient(
        create_app(_settings(), github=gh, open_store=store.open),
        base_url=APP,
        follow_redirects=False,
    )
    r = client.get("/auth/github/start")
    state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
    assert client.cookies[OAUTH_COOKIE].startswith(state)
    r = client.get("/auth/github/callback", params={"code": "good-code", "state": state})
    assert r.status_code == 303 and r.headers["location"] == "/app"
    return client, gh


@pytest.fixture
def alice(store: MemoryStore) -> TestClient:
    return sign_in(store, ALICE, "alice", 1)[0]


@pytest.fixture
def bob(store: MemoryStore) -> TestClient:
    return sign_in(store, BOB, "bob", 2)[0]


def decision_of(store: MemoryStore, rid: int) -> UUID:
    return next(k[1] for k in store.results if k[0] == rid)


def session(store: MemoryStore, client: TestClient) -> Any:
    return store.sessions[token_hash(client.cookies[SESSION_COOKIE])]


# --- sign-in records what GitHub says -------------------------------------------------------


def test_sign_in_asks_github_for_repositories_before_revoking_the_token(
    store: MemoryStore,
) -> None:
    client, gh = sign_in(store, ALICE, "alice", 1)
    assert gh.calls == ["user", "repos", "revoke"]
    assert gh.revoked == [gh.token]
    s = session(store, client)
    assert s.grants == {AGENT: INSTALL, OTHER: INSTALL}
    left = s.access_until - datetime.now(UTC)
    assert ACCESS_TTL - timedelta(minutes=1) < left <= ACCESS_TTL


def test_a_failed_repository_list_still_signs_in_but_shows_nothing(store: MemoryStore) -> None:
    client, gh = sign_in(store, None, "carol", 3)
    assert gh.revoked == [gh.token]  # revoked all the same
    s = session(store, client)
    assert s.access_until is None and s.grants == {}
    r = client.get("/app")
    assert r.status_code == 200 and "Refresh your repository list" in r.text
    assert "octo-org" not in r.text and "rival" not in r.text
    assert client.get("/app/octo-org/agent").status_code == 404


# --- pages ----------------------------------------------------------------------------------


def test_app_lists_only_the_repositories_github_listed(alice: TestClient, bob: TestClient) -> None:
    r = alice.get("/app")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert 'href="/app/octo-org/agent"' in r.text and 'href="/app/octo-org/other"' in r.text
    assert "rival" not in r.text
    # The repository with the newest result comes first.
    assert r.text.index("octo-org/agent") < r.text.index("octo-org/other")
    r = bob.get("/app")
    assert 'href="/app/rival/secret"' in r.text and "octo-org" not in r.text


def test_a_repository_page_shows_its_history_and_charts(
    store: MemoryStore, alice: TestClient
) -> None:
    r = alice.get("/app/octo-org/agent")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert "PR #4" in r.text and "PR #3" in r.text and "PR #9" not in r.text
    for d in (k[1] for k in store.results if k[0] == AGENT):
        assert f'href="/app/octo-org/agent/decisions/{d}"' in r.text
    assert 'class="chart-svg"' in r.text and "Answer correctness" in r.text
    assert "Table view of the charts" in r.text
    assert '<script src="/static/js/charts.js" defer></script>' in r.text
    # Names are matched the way GitHub matches them.
    assert alice.get("/app/OCTO-ORG/Agent").status_code == 200


def test_a_repository_without_results_says_so(alice: TestClient) -> None:
    r = alice.get("/app/octo-org/other")
    assert r.status_code == 200 and "No results yet" in r.text and "chart-svg" not in r.text


def test_the_decision_page_renders_the_stored_report(store: MemoryStore, alice: TestClient) -> None:
    newest = max(
        (v[0] for k, v in store.results.items() if k[0] == AGENT), key=lambda r: r.decided_at
    )
    r = alice.get(f"/app/octo-org/agent/decisions/{newest.decision_id}")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert "PR #4" in r.text and "Blocked" in r.text
    assert "Retrieval recall@5" in r.text and "gold-024" in r.text
    assert 'href="https://github.com/octo-org/agent/pull/4"' in r.text
    assert f'href="https://github.com/octo-org/agent/commit/{"c" * 40}"' in r.text
    assert 'href="https://github.com/octo-org/agent/actions/runs/42"' in r.text
    # The runs' case rows aren't on this page.
    assert "repeat_idx" not in r.text


def test_free_text_is_escaped_and_never_becomes_a_link(store: MemoryStore) -> None:
    bad = result(AGENT, 5, run_id="42/../../evil")
    verdict = bad.report["verdict"]
    verdict["suggestions"] = ["<script>alert(1)</script> https://evil.example/x"]
    verdict["metrics"][0]["reason"] = '<img src=x onerror="alert(2)">'
    verdict["metrics"][0]["comparison"]["metric"] = "<b>bold</b>"
    verdict["flipped"][0]["case_id"] = "</td><a href='//evil.example'>"
    save(store, bad)
    client, _ = sign_in(store, ALICE, "alice", 1)
    for path in ("/app/octo-org/agent", f"/app/octo-org/agent/decisions/{bad.decision_id}"):
        html = client.get(path).text
        assert "<script>alert" not in html and "<img src=x" not in html, path
        assert "<b>bold" not in html and "&lt;b&gt;bold" in html, path
        hrefs = re.findall(r'href="([^"]*)"', html) + re.findall(r"href='([^']*)'", html)
        assert not [h for h in hrefs if "evil" in h], path
    # A run id that isn't digits gives no workflow link at all.
    html = client.get(f"/app/octo-org/agent/decisions/{bad.decision_id}").text
    assert "/actions/runs/" not in html and "&lt;script&gt;" in html


def test_unknown_and_forbidden_look_the_same(store: MemoryStore, alice: TestClient) -> None:
    secret_decision = decision_of(store, SECRET)
    own = decision_of(store, AGENT)
    paths = [
        "/app/rival/secret",  # exists, not alice's
        f"/app/rival/secret/decisions/{secret_decision}",
        "/app/nobody/nothing",  # doesn't exist
        f"/app/octo-org/agent/decisions/{secret_decision}",  # another repository's decision
        f"/app/octo-org/other/decisions/{own}",  # her decision, under her other repository
        f"/app/octo-org/agent/decisions/{uuid4()}",
        "/app/octo-org/agent/decisions/not-a-uuid",
        "/app/-bad-/agent",
        "/app/octo-org/agent?page=0",
        "/app/octo-org/agent?page=2",  # past the last page
        "/app/octo-org/agent?page=x",
        "/app/octo-org/agent?page=99999999999999999999",
    ]
    bodies = set()
    for path in paths:
        r = alice.get(path)
        assert r.status_code == 404, path
        assert r.headers["cache-control"] == "no-store", path
        assert "rival" not in r.text and str(secret_decision) not in r.text, path
        bodies.add(r.text)
    assert len(bodies) == 1  # nothing in the page tells the cases apart


def test_signed_out_every_dashboard_page_goes_to_sign_in(store: MemoryStore) -> None:
    client = TestClient(
        create_app(_settings(), github=FakeGitHub(), open_store=store.open),
        base_url=APP,
        follow_redirects=False,
    )
    paths = (
        "/app",
        "/app/setup",
        "/app/octo-org/agent",
        f"/app/octo-org/agent/decisions/{decision_of(store, AGENT)}",
    )
    for path in paths:
        r = client.get(path)
        assert r.status_code == 303 and r.headers["location"] == f"{SITE}/signin", path
    client.cookies.set(SESSION_COOKIE, "x" * 43)  # well-formed, unknown
    assert client.get("/app/octo-org/agent").status_code == 303
    assert client.get("/app/setup?fragment=1").status_code == 401


def test_access_ends_after_a_day(store: MemoryStore, alice: TestClient) -> None:
    session(store, alice).access_until = datetime.now(UTC) - timedelta(seconds=1)
    assert alice.get("/app/octo-org/agent").status_code == 404
    r = alice.get("/app")
    assert "Refresh your repository list" in r.text and "octo-org/agent" not in r.text
    assert f'href="{APP}/auth/github/start"' in r.text


def test_access_follows_the_installation_at_once(store: MemoryStore, alice: TestClient) -> None:
    assert alice.get("/app/octo-org/other").status_code == 200
    # Moved to another installation: the sign-in's list no longer vouches for it.
    asyncio.run(
        store.save_installation(
            Installation(99, 5, "octo-org", "Organization"), [Repo(OTHER, "octo-org/other", False)]
        )
    )
    assert alice.get("/app/octo-org/other").status_code == 404
    # Uninstalled: gone, results and all.
    asyncio.run(store.delete_installation(INSTALL))
    assert alice.get("/app/octo-org/agent").status_code == 404
    assert "octo-org" not in alice.get("/app").text


def test_signing_out_ends_access(store: MemoryStore, alice: TestClient) -> None:
    token = alice.cookies[SESSION_COOKIE]
    csrf = re.search(r'name="csrf" value="([^"]+)"', alice.get("/app/settings").text)
    assert csrf
    alice.post("/signout", data={"csrf": csrf.group(1)})
    alice.cookies.set(SESSION_COOKIE, token)  # a copied cookie
    assert alice.get("/app/octo-org/agent").status_code == 303
    assert token_hash(token) not in store.sessions


# --- isolation: every route, both ways ------------------------------------------------------


def _routes(routes: Any, prefix: str = "") -> list[tuple[str, APIRoute]]:
    """Every APIRoute with its path prefix, looking inside included routers (FastAPI 0.165 wraps
    each one; older versions copy their routes up)."""
    out: list[tuple[str, APIRoute]] = []
    for r in routes:
        inner = getattr(r, "original_router", None)
        if inner is not None:
            context = getattr(r, "include_context", None)
            out += _routes(inner.routes, prefix + getattr(context, "prefix", ""))
        elif isinstance(r, APIRoute):
            out.append((prefix, r))
    return out


def _dashboard_routes(client: TestClient) -> list[str]:
    """Every GET route under /app, so a route added later is covered without editing this."""
    paths = [
        prefix + r.path
        for prefix, r in _routes(client.app.routes)  # type: ignore[attr-defined]
        if (prefix + r.path).startswith("/app") and "GET" in (r.methods or set())
    ]
    assert {"/app", "/app/setup", "/app/{owner}/{repo}"} <= set(paths)
    return paths


@pytest.mark.parametrize("who", ["alice", "bob"])
def test_no_url_shows_another_users_repository(
    store: MemoryStore, alice: TestClient, bob: TestClient, who: str
) -> None:
    me, mine, theirs, their_rid = (
        (alice, "octo-org/agent", "rival/secret", SECRET)
        if who == "alice"
        else (bob, "rival/secret", "octo-org/agent", AGENT)
    )
    their_decision = str(decision_of(store, their_rid))
    for template in _dashboard_routes(me):
        for name in (theirs, theirs.upper(), mine):
            owner, repo = name.split("/")
            path = template.format(owner=owner, repo=repo, decision=their_decision)
            for query in ("", "?page=1", "?fragment=1"):
                r = me.get(path + query)
                assert theirs not in r.text and their_decision not in r.text, path + query
                if "{" in template and name != mine:
                    assert r.status_code == 404, path + query


# --- the setup checklist --------------------------------------------------------------------


def test_the_setup_checklist_follows_the_database(store: MemoryStore) -> None:
    newcomer, _ = sign_in(store, [], "dana", 4)
    page = newcomer.get("/app/setup")
    assert page.status_code == 200 and 'data-poll="/app/setup?fragment=1"' in page.text
    assert f"dashboard-url: {APP}" in page.text
    frag = newcomer.get("/app/setup?fragment=1")
    assert frag.status_code == 200 and "<html" not in frag.text
    assert frag.headers["cache-control"] == "no-store"
    assert 'data-complete="false"' in frag.text and frag.text.count('class="done"') == 1

    # Installed, and listed at the next sign-in.
    asyncio.run(
        store.save_installation(Installation(55, 4, "dana", "User"), [Repo(3001, "dana/bot", True)])
    )
    dana, _ = sign_in(store, [Grant(3001, 55)], "dana", 4)
    assert dana.get("/app/setup?fragment=1").text.count('class="done"') == 2

    # The workflow sends something this site can't read.
    asyncio.run(store.record_upload(3001, "invalid"))
    frag = dana.get("/app/setup?fragment=1")
    assert frag.text.count('class="done"') == 3 and "Update the action" in frag.text

    save(store, result(3001, 1, verdict="pass"))
    asyncio.run(store.record_upload(3001, "stored"))
    frag = dana.get("/app/setup?fragment=1")
    assert 'data-complete="true"' in frag.text and frag.text.count('class="done"') == 4
    assert "Update the action" not in frag.text


def test_checklist_states() -> None:
    now = datetime.now(UTC)
    card = RepoCard(1, "a/b", True, False, 0, None, None, None, None)
    assert checklist([], None)["fresh"] is False
    assert checklist([card], now - timedelta(seconds=1))["steps"]["installed"] is False
    state = checklist([card], now + timedelta(hours=1))
    assert state["steps"] == {"installed": True, "sending": False, "received": False}
    stored = replace(card, results=1)
    assert checklist([stored], now + timedelta(hours=1))["complete"] is True
    sent = replace(card, last_upload_at=now, last_upload_outcome="rate_limited")
    assert "limit" in (checklist([sent], now + timedelta(hours=1))["problem"] or "")


# --- links and names ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "ok"),
    [
        ("octo-org/agent", True),
        ("o/a.b_c-d", True),
        ("-x/a", False),
        ("o/..", False),
        ("o/a/b", False),
        ("o/a b", False),
        ("o/<a>", False),
        ("o", False),
        ("o/" + "a" * 101, False),
    ],
)
def test_repository_names(name: str, ok: bool) -> None:
    assert valid_name(name) is ok
    assert (repo_path(name) is not None) is ok


def test_github_links_come_only_from_checked_values() -> None:
    d = StoredDecision(
        decision_id=uuid4(),
        pr_number=7,
        head_sha="a" * 40,
        base_sha=None,
        verdict="pass",
        decided_at=datetime.now(UTC),
        received_at=datetime.now(UTC),
        run_id="123",
        report={},
        runs=[],
    )
    assert github_links("octo-org/agent", d) == {
        "repo": "https://github.com/octo-org/agent",
        "pr": "https://github.com/octo-org/agent/pull/7",
        "commit": "https://github.com/octo-org/agent/commit/" + "a" * 40,
        "run": "https://github.com/octo-org/agent/actions/runs/123",
    }
    odd = replace(d, head_sha="zz", run_id="１２３")  # full-width digits
    assert set(github_links("octo-org/agent", odd)) == {"repo", "pr"}
    assert github_links("evil.example/../x", d) == {}


# --- charts ---------------------------------------------------------------------------------


def _row(verdict: str, days: int, metrics: list[Any], pr: int = 1) -> HistoryRow:
    at = datetime.now(UTC) - timedelta(days=days)
    return HistoryRow(uuid4(), pr, "c" * 40, verdict, at, metrics, 0.5)


def _m(name: str, base: object, cand: object, verdict: str = "pass") -> dict[str, Any]:
    kind = "relative" if name.startswith(("latency", "cost")) else "absolute"
    delta = None
    if isinstance(base, float) and isinstance(cand, float):
        delta = cand / base - 1 if kind == "relative" else cand - base
    comparison = {"metric": name, "kind": kind, "baseline": base, "candidate": cand}
    return {"comparison": {**comparison, "delta": delta}, "verdict": verdict}


def test_verdict_strip_encodes_severity_by_height_too() -> None:
    rows = [_row("block", 0, []), _row("warn", 1, []), _row("pass", 2, []), _row("odd", 3, [])]
    strip = charts.verdict_strip(rows)
    assert [c.verdict for c in strip.columns] == ["no_verdict", "pass", "warn", "block"]

    def height(path: str) -> float:
        bottom = float(path.split()[0].split(",")[1])
        top = min(float(n.split(",")[1]) for n in path.split() if "," in n)
        return bottom - top

    heights = [height(c.path) for c in strip.columns]
    assert heights == sorted(heights) and len(set(heights)) == 4
    assert strip.counts == {"pass": 1, "warn": 1, "block": 1, "no_verdict": 1}
    assert strip.points[-1]["rows"] == [["Verdict", "Blocked", "v-block"]]


def test_metric_charts_split_lines_at_gaps_and_mark_blocks() -> None:
    rows = [
        _row("block", 0, [_m("answer_correctness", 0.9, 0.7, "block")], pr=4),
        _row("pass", 1, [_m("latency_p95", 8.0, 9.0)], pr=3),
        _row("pass", 2, [_m("answer_correctness", 0.9, 0.88)], pr=2),
        _row("pass", 3, [_m("answer_correctness", 0.9, 0.91)], pr=1),
    ]
    assert charts.metric_names(rows) == ["answer_correctness", "latency_p95"]
    chart = charts.metric_chart(rows, "answer_correctness")
    assert chart is not None
    # PRs 1 and 2 joined; PR 3 didn't measure it, so PR 4 stands alone.
    assert len(chart.candidate) == 1 and len(chart.candidate[0].split()) == 2
    assert len(chart.blocked) == 1 and chart.latest == "0.70" and chart.latest_delta == "−0.20"
    assert chart.latest_verdict == "block" and chart.end == chart.blocked[0]
    assert chart.points[2]["rows"] == [["", "Not measured", ""]]
    ys = [t.y for t in chart.ticks]
    assert ys == sorted(ys, reverse=True) and len(ys) >= 2
    lat = charts.metric_chart(rows, "latency_p95")
    assert lat is not None and lat.latest == "9.0 s" and lat.latest_delta == "+12%"
    assert lat.candidate == [] and lat.end is not None  # one point: a dot, no line
    assert charts.metric_chart(rows, "nothing") is None
    assert charts.table_view(rows[:1], ["answer_correctness"]) == [
        ["#4", charts.when(rows[0].decided_at), "Blocked", "0.70 (0.90)"]
    ]


def test_charts_survive_odd_values() -> None:
    rows = [
        _row("pass", 0, [_m("x", "0.5", True), "junk", {"comparison": "junk"}]),
        _row("pass", 1, [_m("x", float("nan"), 0.5)]),
        _row("pass", 2, [_m("x", 0.5, 0.5)]),
    ]
    chart = charts.metric_chart(rows, "x")
    assert chart is not None and chart.latest == "0.50"
    assert charts.fmt_value("cost_per_success", 0.0022) == "$0.0022"
    assert charts.fmt_value("cost", 1.5) == "$1.50"
    assert charts.fmt_value("x", None) == charts.fmt_value("x", "1") == "—"
    assert charts.fmt_delta("absolute", 0) == "±0.00"
    assert charts.label("my_custom_metric") == "My custom metric"
