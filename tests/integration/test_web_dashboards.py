"""Per-repository dashboards on Postgres: the app with `PostgresStore` on a fresh website database
(web/sql/), real results stored by `save_result`, and users signed in through a fake GitHub that
lists different repositories. Needs the compose Postgres (`make up`).

The same isolation rules as tests/unit/test_web_dashboards.py, checked against the SQL that
production runs: every dashboard read joins `session_repos`.
"""

from __future__ import annotations

import asyncio
import copy
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentgate.upload import build_payload
from tests.unit.upload_samples import demo_decision
from tests.unit.web_fakes import FakeGitHub
from web.accounts import SESSION_COOKIE
from web.app import create_app, postgres_store
from web.github import GitHubUser, Grant
from web.migrate import apply_web_migrations
from web.settings import WebSettings
from web.store import GateResult, Installation, PostgresStore, Repo, UploadLimits, token_hash

pytestmark = pytest.mark.integration

APP = "https://app.example.dev"
SITE = "https://site.example.dev"
INSTALL, RIVAL_INSTALL = 77, 88
AGENT, OTHER, SECRET = 1001, 1002, 2001
ALICE = [Grant(AGENT, INSTALL), Grant(OTHER, INSTALL)]


@cache
def _payload() -> dict[str, Any]:
    report, runs = demo_decision("top-k-1")
    return build_payload(report, runs, pr_number=1, head_sha="c" * 40)


def _result(rid: int, pr: int, verdict: str, days_ago: float = 0) -> GateResult:
    payload = copy.deepcopy(_payload())
    report = payload["report"]
    report["decision_id"] = str(uuid4())
    report["verdict"]["verdict"] = verdict
    return GateResult(
        repository_id=rid,
        decision_id=UUID(report["decision_id"]),
        pr_number=pr,
        head_sha="c" * 40,
        base_sha=None,
        run_url=None,
        verdict=verdict,
        decided_at=datetime.now(UTC) - timedelta(days=days_ago),
        report=report,
        runs=payload["runs"],
        event_name="pull_request",
        run_id="4242",
    )


async def _fill(url: str) -> dict[int, list[UUID]]:
    """octo-org/agent with 60 results (two pages), octo-org/other with none, rival/secret
    with 2. Returns each repository's decision ids, oldest first."""
    await apply_web_migrations(url)
    ids: dict[int, list[UUID]] = {AGENT: [], SECRET: []}
    async with PostgresStore.connect(url) as store:
        await store.save_installation(
            Installation(INSTALL, 4242, "octo-org", "Organization"),
            [Repo(AGENT, "octo-org/agent", True), Repo(OTHER, "octo-org/other", False)],
        )
        await store.save_installation(
            Installation(RIVAL_INSTALL, 9, "rival", "User"), [Repo(SECRET, "rival/secret", True)]
        )
        for rid, n in ((AGENT, 60), (SECRET, 2)):
            for i in range(n):
                r = _result(rid, i + 1, "block" if i % 3 == 0 else "pass", days_ago=n - i)
                assert await store.save_result(r, UploadLimits(per_hour=100)) == "stored"
                ids[rid].append(r.decision_id)
    return ids


@pytest.fixture
def world(web_url: str) -> dict[int, list[UUID]]:
    _payload()  # builds the demo decision, which runs its own event loop: before ours
    return asyncio.run(_fill(web_url))


def _sign_in(web_url: str, grants: list[Grant] | None, login: str, gid: int) -> TestClient:
    cfg = WebSettings(
        _env_file=None,
        web_site_url=SITE,
        web_app_url=APP,
        web_database_url=SecretStr(web_url),
        github_app_client_id="Iv23li-client",
        github_app_client_secret=SecretStr("not-a-real-secret"),
    )
    gh = FakeGitHub(who=GitHubUser(gid, login, None), grants=grants or [])
    gh.fail_repos = grants is None
    client = TestClient(
        create_app(cfg, github=gh, open_store=postgres_store(web_url)),
        base_url=APP,
        follow_redirects=False,
    )
    r = client.get("/auth/github/start")
    state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
    r = client.get("/auth/github/callback", params={"code": "good-code", "state": state})
    assert r.status_code == 303
    return client


def _sql(url: str, query: str, *args: object) -> list[tuple[Any, ...]]:
    with psycopg.connect(url, autocommit=True) as conn:
        cur = conn.execute(query.encode(), args)
        return cur.fetchall() if cur.description else []


def test_sign_in_stores_the_repository_list_for_a_day(
    web_url: str, world: dict[int, list[UUID]]
) -> None:
    alice = _sign_in(web_url, ALICE, "alice", 1)
    id_hash = token_hash(alice.cookies[SESSION_COOKIE])
    rows = _sql(
        web_url,
        "SELECT repository_id, installation_id FROM session_repos WHERE id_hash = %s "
        "ORDER BY repository_id",
        id_hash,
    )
    assert rows == [(AGENT, INSTALL), (OTHER, INSTALL)]
    [(left,)] = _sql(
        web_url, "SELECT access_until - now() FROM sessions WHERE id_hash = %s", id_hash
    )
    assert timedelta(hours=23, minutes=59) < left <= timedelta(hours=24)
    # A failed listing: signed in, nothing visible, the list marked as never checked.
    carol = _sign_in(web_url, None, "carol", 3)
    carol_hash = token_hash(carol.cookies[SESSION_COOKIE])
    assert _sql(web_url, "SELECT access_until FROM sessions WHERE id_hash = %s", carol_hash) == [
        (None,)
    ]
    assert "octo-org" not in carol.get("/app").text


def test_pages_on_postgres(web_url: str, world: dict[int, list[UUID]]) -> None:
    alice = _sign_in(web_url, ALICE, "alice", 1)
    home = alice.get("/app")
    assert home.status_code == 200 and "octo-org/agent" in home.text and "rival" not in home.text
    page1 = alice.get("/app/octo-org/agent")
    assert page1.status_code == 200 and "PR #60<" in page1.text and "Page 1 of 2" in page1.text
    page2 = alice.get("/app/octo-org/agent?page=2")
    assert page2.status_code == 200 and "PR #1<" in page2.text and "PR #60<" not in page2.text
    assert alice.get("/app/octo-org/agent?page=3").status_code == 404
    assert alice.get("/app/Octo-Org/AGENT").status_code == 200
    r = alice.get(f"/app/octo-org/agent/decisions/{world[AGENT][-1]}")
    assert r.status_code == 200 and "Retrieval recall@5" in r.text
    assert 'href="https://github.com/octo-org/agent/actions/runs/4242"' in r.text


def test_the_decision_query_leaves_the_case_rows_in_the_database(
    web_url: str, world: dict[int, list[UUID]]
) -> None:
    alice = _sign_in(web_url, [Grant(AGENT, INSTALL)], "alice", 1)
    id_hash = token_hash(alice.cookies[SESSION_COOKIE])

    async def read() -> Any:
        async with PostgresStore.connect(web_url) as store:
            return await store.decision(id_hash, AGENT, world[AGENT][0])

    d = asyncio.run(read())
    assert d is not None and len(d.runs) == 4
    assert all("rows" not in r and "run_id" in r for r in d.runs)


@pytest.mark.parametrize("who", ["alice", "bob"])
def test_no_url_shows_another_users_repository(
    web_url: str, world: dict[int, list[UUID]], who: str
) -> None:
    if who == "alice":
        me = _sign_in(web_url, ALICE, "alice", 1)
        mine, theirs, their_ids = "octo-org/agent", "rival/secret", world[SECRET]
    else:
        me = _sign_in(web_url, [Grant(SECRET, RIVAL_INSTALL)], "bob", 2)
        mine, theirs, their_ids = "rival/secret", "octo-org/agent", world[AGENT]
    templates = (
        "/app",
        "/app/setup",
        "/app/setup?fragment=1",
        "/app/{owner}/{repo}",
        "/app/{owner}/{repo}?page=2",
        "/app/{owner}/{repo}/decisions/{decision}",
    )
    for template in templates:
        for name in (theirs, theirs.swapcase(), mine):
            owner, repo = name.split("/")
            for decision in (their_ids[0], their_ids[-1]):
                path = template.format(owner=owner, repo=repo, decision=decision)
                r = me.get(path)
                assert theirs not in r.text, path
                assert not any(str(d) in r.text for d in their_ids), path
                if "{" in template and name != mine:
                    assert r.status_code == 404, path


def test_access_ends_when_the_list_expires_or_the_app_moves(
    web_url: str, world: dict[int, list[UUID]]
) -> None:
    alice = _sign_in(web_url, ALICE, "alice", 1)
    id_hash = token_hash(alice.cookies[SESSION_COOKIE])
    assert alice.get("/app/octo-org/other").status_code == 200

    async def move() -> None:
        async with PostgresStore.connect(web_url) as store:
            await store.save_installation(
                Installation(99, 5, "octo-org", "Organization"),
                [Repo(OTHER, "octo-org/other", False)],
            )

    asyncio.run(move())
    assert alice.get("/app/octo-org/other").status_code == 404
    assert alice.get("/app/octo-org/agent").status_code == 200

    _sql(web_url, "UPDATE sessions SET access_until = now() - interval '1 second'")
    assert alice.get("/app/octo-org/agent").status_code == 404
    assert "Refresh your repository list" in alice.get("/app").text

    # A new sign-in refreshes it; deleting the account takes the list with the session.
    alice = _sign_in(web_url, [Grant(AGENT, INSTALL)], "alice", 1)
    assert alice.get("/app/octo-org/agent").status_code == 200
    _sql(web_url, "DELETE FROM users WHERE login = 'alice'")
    assert _sql(web_url, "SELECT count(*) FROM session_repos WHERE id_hash = %s", id_hash) == [(0,)]


def test_uninstalling_hides_and_deletes_at_once(web_url: str, world: dict[int, list[UUID]]) -> None:
    alice = _sign_in(web_url, [Grant(AGENT, INSTALL)], "alice", 1)

    async def uninstall() -> None:
        async with PostgresStore.connect(web_url) as store:
            await store.delete_installation(INSTALL)

    asyncio.run(uninstall())
    assert alice.get("/app/octo-org/agent").status_code == 404
    assert _sql(web_url, "SELECT count(*) FROM gate_results WHERE repository_id = %s", AGENT) == [
        (0,)
    ]


def test_upload_attempts_reach_the_checklist(web_url: str, world: dict[int, list[UUID]]) -> None:
    async def record() -> None:
        async with PostgresStore.connect(web_url) as store:
            await store.record_upload(OTHER, "invalid")

    asyncio.run(record())
    [(at, outcome)] = _sql(
        web_url,
        "SELECT last_upload_at, last_upload_outcome FROM repos WHERE repository_id = %s",
        OTHER,
    )
    assert at is not None and outcome == "invalid"
    erin = _sign_in(web_url, [Grant(OTHER, INSTALL)], "erin", 5)
    frag = erin.get("/app/setup?fragment=1").text
    assert frag.count('class="done"') == 3 and "Update the action" in frag
    with pytest.raises(psycopg.errors.CheckViolation):
        _sql(web_url, "UPDATE repos SET last_upload_outcome = 'made-up'")
