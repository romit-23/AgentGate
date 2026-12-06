"""Webhooks (web/webhooks.py) and uploads (web/ingest.py), with an in-memory store, a fake OIDC
issuer and signed deliveries: no network, no database."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentgate.upload import build_payload
from tests.unit.upload_samples import demo_decision
from tests.unit.web_fakes import FakeIssuer, MemoryStore
from web.app import create_app
from web.oidc import ActionsTokenVerifier
from web.settings import WebSettings
from web.store import UploadLimits
from web.webhooks import signature

APP = "https://app.example.dev"
SECRET = "whsec-test-only"
REPO_ID, OTHER_ID, INSTALL = 1296269, 555, 77
SHA = "c" * 40


def _settings(**overrides: object) -> WebSettings:
    values: dict[str, object] = {
        "web_site_url": "https://site.example.dev",
        "web_app_url": APP,
        "web_database_url": SecretStr("postgresql://unused"),
        "github_app_webhook_secret": SecretStr(SECRET),
    }
    values.update(overrides)
    return WebSettings(_env_file=None, **values)  # type: ignore[arg-type]


@pytest.fixture
def store() -> MemoryStore:
    return MemoryStore()


@pytest.fixture
def issuer() -> FakeIssuer:
    return FakeIssuer(APP)


@pytest.fixture
def client(store: MemoryStore, issuer: FakeIssuer) -> TestClient:
    verifier = ActionsTokenVerifier(APP, keys=issuer)
    app = create_app(_settings(), open_store=store.open, oidc=verifier)
    return TestClient(app, base_url=APP)


# --- webhooks -------------------------------------------------------------------------------


def _installation(action: str = "created", **extra: Any) -> dict[str, Any]:
    return {
        "action": action,
        "installation": {
            "id": INSTALL,
            "account": {"id": 4242, "login": "octo-org", "type": "Organization"},
        },
        **extra,
    }


def _repo(rid: int, name: str = "agent", private: bool = True) -> dict[str, Any]:
    return {"id": rid, "full_name": f"octo-org/{name}", "private": private, "name": name}


def deliver(
    client: TestClient,
    event: str,
    payload: dict[str, Any],
    delivery: str,
    secret: str = SECRET,
) -> Any:
    body = json.dumps(payload).encode()
    return client.post(
        "/api/v1/github/webhook",
        content=body,
        headers={
            "x-github-event": event,
            "x-github-delivery": delivery,
            "x-hub-signature-256": signature(secret.encode(), body),
            "content-type": "application/json",
        },
    )


def install(client: TestClient, *repos: dict[str, Any], delivery: str = "d-install") -> None:
    payload = _installation(repositories=list(repos) or [_repo(REPO_ID)])
    assert deliver(client, "installation", payload, delivery).json() == {"status": "applied"}


def test_installing_the_app_registers_its_repositories(
    client: TestClient, store: MemoryStore
) -> None:
    install(client, _repo(REPO_ID), _repo(OTHER_ID, "other", private=False))
    assert store.installations[INSTALL].account_login == "octo-org"
    assert {rid: (r.full_name, r.private) for rid, (r, _) in store.repos.items()} == {
        REPO_ID: ("octo-org/agent", True),
        OTHER_ID: ("octo-org/other", False),
    }


@pytest.mark.parametrize(
    "headers",
    [
        {},  # unsigned
        {"x-hub-signature-256": "sha256=" + "0" * 64},
        {"x-hub-signature-256": "sha1=abc"},
    ],
)
def test_unsigned_or_wrongly_signed_deliveries_change_nothing(
    client: TestClient, store: MemoryStore, headers: dict[str, str]
) -> None:
    body = json.dumps(_installation(repositories=[_repo(REPO_ID)])).encode()
    r = client.post(
        "/api/v1/github/webhook",
        content=body,
        headers={"x-github-event": "installation", "x-github-delivery": "d1", **headers},
    )
    assert r.status_code == 401
    assert deliver(client, "installation", _installation(), "d2", secret="wrong").status_code == 401
    assert store.installations == {} and store.deliveries == set()


def test_a_replayed_delivery_is_applied_once(client: TestClient, store: MemoryStore) -> None:
    install(client, delivery="d-created")
    assert deliver(client, "installation", _installation("deleted"), "d-deleted").status_code == 200
    assert store.installations == {}
    # Replaying the old "created" can't bring the installation back.
    payload = _installation(repositories=[_repo(REPO_ID)])
    assert deliver(client, "installation", payload, "d-created").json() == {"status": "duplicate"}
    assert store.installations == {} and store.repos == {}


def test_repositories_added_removed_and_suspension(
    client: TestClient, store: MemoryStore, issuer: FakeIssuer
) -> None:
    install(client, _repo(REPO_ID))
    added = _installation("added", repositories_added=[_repo(OTHER_ID, "other")])
    assert deliver(client, "installation_repositories", added, "d2").status_code == 200
    assert set(store.repos) == {REPO_ID, OTHER_ID}

    assert upload(client, issuer).status_code == 201
    removed = _installation("removed", repositories_removed=[{"id": REPO_ID}])
    assert deliver(client, "installation_repositories", removed, "d3").status_code == 200
    assert set(store.repos) == {OTHER_ID} and store.results == {}  # its results went too

    assert deliver(client, "installation", _installation("suspend"), "d4").status_code == 200
    assert INSTALL in store.suspended
    assert deliver(client, "installation", _installation("unsuspend"), "d5").status_code == 200
    assert INSTALL not in store.suspended


def test_other_events_pings_and_bad_deliveries(client: TestClient, store: MemoryStore) -> None:
    assert deliver(client, "ping", {"zen": "hi"}, "p1").json() == {"status": "pong"}
    assert deliver(client, "push", {"ref": "x"}, "p2").status_code == 202
    assert deliver(client, "installation", {"action": "created"}, "p3").status_code == 400
    bad_name = _installation(repositories=[{"id": 1, "full_name": "../../etc", "private": True}])
    assert deliver(client, "installation", bad_name, "p4").status_code == 400
    assert deliver(client, "installation", _installation(), "").status_code == 400
    big = _installation(repositories=[_repo(i, f"r{i}") for i in range(1, 2)], pad="x" * 5_000_000)
    assert deliver(client, "installation", big, "p5").status_code == 413
    assert store.installations == {}


# --- uploads --------------------------------------------------------------------------------


def _upload_body(**overrides: Any) -> dict[str, Any]:
    report, runs = demo_decision("top-k-1")
    body = build_payload(
        report,
        runs,
        pr_number=7,
        head_sha=SHA,
        base_sha="d" * 40,
        run_url="https://github.com/octo-org/agent/actions/runs/42",
    )
    body.update(overrides)
    return body


def upload(
    client: TestClient,
    issuer: FakeIssuer,
    body: dict[str, Any] | None = None,
    **claims: Any,
) -> Any:
    token = issuer.token(**claims)
    return client.post(
        "/api/v1/ingest",
        json=body if body is not None else _upload_body(),
        headers={"authorization": f"Bearer {token}"},
    )


def test_an_upload_is_stored_under_the_tokens_repository(
    client: TestClient, store: MemoryStore, issuer: FakeIssuer
) -> None:
    install(client, _repo(REPO_ID), _repo(OTHER_ID, "other"))
    r = upload(client, issuer)
    assert r.status_code == 201 and r.json()["status"] == "stored"
    assert r.headers["cache-control"] == "no-store"
    [(key, (result, _))] = store.results.items()
    report, _ = demo_decision("top-k-1")
    assert key == (REPO_ID, UUID(str(report.decision_id)))
    assert (result.pr_number, result.head_sha, result.verdict) == (7, SHA, "block")
    assert len(result.runs) == 4 and result.report["verdict"]["verdict"] == "block"
    # Retried: stored once.
    again = upload(client, issuer)
    assert again.status_code == 200 and again.json()["status"] == "duplicate"
    assert len(store.results) == 1


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"authorization": "Basic abc"},
        {"authorization": "Bearer"},
        {"authorization": "Bearer x.y.z"},
    ],
)
def test_uploads_need_a_valid_token(
    client: TestClient, store: MemoryStore, headers: dict[str, str]
) -> None:
    install(client)
    r = client.post("/api/v1/ingest", json=_upload_body(), headers=headers)
    assert r.status_code == 401 and r.json() == {"error": "unauthorized"}
    assert r.headers["www-authenticate"] == "Bearer" and store.results == {}


def test_a_token_for_another_site_is_refused(
    client: TestClient, store: MemoryStore, issuer: FakeIssuer
) -> None:
    install(client)
    assert upload(client, issuer, aud="https://other-site.dev").status_code == 401
    assert store.results == {}


def test_only_repositories_with_the_app_installed_can_upload(
    client: TestClient, store: MemoryStore, issuer: FakeIssuer
) -> None:
    r = upload(client, issuer)
    assert r.status_code == 403 and "isn't installed" in r.json()["error"]
    install(client, _repo(OTHER_ID, "other"))
    assert (
        upload(client, issuer).status_code == 403
    )  # the token's repository isn't the one installed
    install(client, _repo(REPO_ID), delivery="d-again")
    deliver(client, "installation", _installation("suspend"), "d-suspend")
    assert upload(client, issuer).status_code == 403
    assert store.results == {}


def test_bad_bodies_say_what_is_wrong_without_echoing_it(
    client: TestClient, store: MemoryStore, issuer: FakeIssuer
) -> None:
    install(client)
    body = _upload_body()
    body["pull_request"] = {**body["pull_request"], "head_sha": "<script>alert(1)</script>"}
    r = upload(client, issuer, body)
    assert r.status_code == 422 and "<script>" not in r.text
    assert any(p["loc"] == "pull_request.head_sha" for p in r.json()["problems"])
    assert upload(client, issuer, _upload_body(prompts=["leak"])).status_code == 422
    assert upload(client, issuer, _upload_body(format="agentgate.upload/v9")).status_code == 422
    assert store.results == {}


def test_unknown_nested_fields_are_dropped_before_storage(
    client: TestClient, store: MemoryStore, issuer: FakeIssuer
) -> None:
    install(client)
    body = _upload_body()
    body["runs"][0]["rows"][0]["answer"] = "the agent's answer, which must not be stored"
    body["runs"][0]["rows"][0]["error"] = "a provider error message"
    body["report"]["baseline"]["prompt"] = "a system prompt"
    assert upload(client, issuer, body).status_code == 201
    [(result, _)] = store.results.values()
    stored = json.dumps({"report": result.report, "runs": result.runs})
    assert "must not be stored" not in stored and "provider error" not in stored
    assert "system prompt" not in stored


def test_oversized_uploads_are_refused(
    client: TestClient, store: MemoryStore, issuer: FakeIssuer
) -> None:
    install(client)
    body = _upload_body()
    body["report"]["dataset_id"] = "x" * (3 * 1024 * 1024)
    assert upload(client, issuer, body).status_code == 413


def test_a_renamed_repository_takes_the_tokens_name(
    client: TestClient, store: MemoryStore, issuer: FakeIssuer
) -> None:
    install(client)
    assert upload(client, issuer, repository="octo-org/agent-renamed").status_code == 201
    assert store.repos[REPO_ID][0].full_name == "octo-org/agent-renamed"


def _limited_client(store: MemoryStore, issuer: FakeIssuer, **limits: int) -> TestClient:
    app = create_app(
        _settings(),
        open_store=store.open,
        oidc=ActionsTokenVerifier(APP, keys=issuer),
        upload_limits=UploadLimits(**limits),
    )
    return TestClient(app, base_url=APP)


def _decision(n: int) -> dict[str, Any]:
    body = _upload_body()
    body["report"] = {**body["report"], "decision_id": f"00000000-0000-4000-8000-{n:012d}"}
    return body


@pytest.mark.parametrize(
    "limits", [{"per_hour": 1}, {"per_hour": 1, "per_day": 1, "kept_per_repo": 1}]
)
def test_uploads_are_limited_per_repository(
    store: MemoryStore, issuer: FakeIssuer, limits: dict[str, int]
) -> None:
    client = _limited_client(store, issuer, **limits)
    install(client)
    assert upload(client, issuer, _decision(1)).status_code == 201
    r = upload(client, issuer, _decision(2))
    assert r.status_code == 429 and len(store.results) == 1
    assert upload(client, issuer, _decision(1)).status_code == 200  # a retry isn't a new upload


def test_only_the_newest_results_are_kept(store: MemoryStore, issuer: FakeIssuer) -> None:
    client = _limited_client(store, issuer, per_hour=2, per_day=2, kept_per_repo=2)
    install(client)
    for n in (1, 2):
        assert upload(client, issuer, _decision(n)).status_code == 201
    # Two days later the next upload is allowed, and the oldest result makes room for it.
    store.results = {k: (r, at - timedelta(days=2)) for k, (r, at) in store.results.items()}
    assert upload(client, issuer, _decision(3)).status_code == 201
    assert sorted(str(k[1])[-1] for k in store.results) == ["2", "3"]


def test_limits_that_would_let_pruning_undo_the_rate_limit_are_refused() -> None:
    with pytest.raises(ValueError):
        UploadLimits(per_day=10, kept_per_repo=5)
    with pytest.raises(ValueError):
        UploadLimits(per_hour=10, per_day=5, kept_per_repo=50)


def test_a_full_database_refuses_uploads_instead_of_breaking(
    client: TestClient, store: MemoryStore, issuer: FakeIssuer
) -> None:
    install(client)
    store.full = True
    r = upload(client, issuer)
    assert r.status_code == 503 and store.results == {}


@pytest.mark.parametrize("event", ["push", "workflow_dispatch", "schedule", None])
def test_uploads_come_only_from_pull_request_runs(
    client: TestClient, store: MemoryStore, issuer: FakeIssuer, event: str | None
) -> None:
    install(client)
    assert upload(client, issuer, event_name=event).status_code == 403
    assert upload(client, issuer, event_name="pull_request_target").status_code == 201


def test_the_run_link_comes_from_the_token_not_the_body(
    client: TestClient, store: MemoryStore, issuer: FakeIssuer
) -> None:
    install(client)
    body = _upload_body()
    body["pull_request"]["run_url"] = "https://evil.example/phish"
    future = "2099-01-01T00:00:00Z"
    body["report"] = {**body["report"], "created_at": future}
    assert upload(client, issuer, body, run_id="987").status_code == 201
    [(result, received)] = store.results.values()
    assert result.run_url == "https://github.com/octo-org/agent/actions/runs/987"
    assert (result.event_name, result.run_id) == ("pull_request", "987")
    assert result.decided_at <= received  # a future decision time is clamped to now


def test_refusals_are_remembered_without_asking_the_database_again(
    client: TestClient, store: MemoryStore, issuer: FakeIssuer
) -> None:
    assert upload(client, issuer).status_code == 403
    opened = store.opened
    for _ in range(5):
        assert upload(client, issuer).status_code == 403
    assert store.opened == opened


def test_a_late_created_delivery_cant_bring_an_installation_back(
    client: TestClient, store: MemoryStore, issuer: FakeIssuer
) -> None:
    install(client, delivery="d-created")
    assert deliver(client, "installation", _installation("deleted"), "d-deleted").status_code == 200
    late = _installation(repositories=[_repo(REPO_ID)])
    assert deliver(client, "installation", late, "d-created-redelivered").status_code == 200
    added = _installation("added", repositories_added=[_repo(REPO_ID)])
    assert deliver(client, "installation_repositories", added, "d-added-late").status_code == 200
    assert store.installations == {} and store.repos == {}


def test_a_suspend_before_created_still_counts(
    client: TestClient, store: MemoryStore, issuer: FakeIssuer
) -> None:
    assert deliver(client, "installation", _installation("suspend"), "s1").status_code == 200
    install(client, delivery="s2")
    assert INSTALL in store.suspended
    assert upload(client, issuer).status_code == 403


def test_routes_appear_only_once_configured(store: MemoryStore, issuer: FakeIssuer) -> None:
    def status(cfg: WebSettings, path: str) -> int:
        app = create_app(cfg, open_store=store.open, oidc=ActionsTokenVerifier(APP, keys=issuer))
        return TestClient(app, base_url=APP).post(path, content=b"{}").status_code

    assert status(_settings(github_app_webhook_secret=None), "/api/v1/github/webhook") == 404
    assert status(_settings(web_database_url=None), "/api/v1/github/webhook") == 404
    assert status(_settings(web_app_url=None), "/api/v1/ingest") == 404
    assert status(_settings(github_app_webhook_secret=None), "/api/v1/ingest") == 401


def test_each_upload_attempt_is_noted_for_the_setup_checklist(
    client: TestClient, store: MemoryStore, issuer: FakeIssuer
) -> None:
    install(client)
    body = _upload_body()
    body["report"]["dataset_id"] = "x" * (3 * 1024 * 1024)
    upload(client, issuer, body)
    assert store.uploads[REPO_ID].outcome == "too_large"
    upload(client, issuer, _upload_body(format="agentgate.upload/v9"))
    assert store.uploads[REPO_ID].outcome == "invalid"
    upload(client, issuer)
    assert store.uploads[REPO_ID].outcome == "stored"
    upload(client, issuer)
    assert store.uploads[REPO_ID].outcome == "duplicate"
    # A token that fails never counts.
    client.post("/api/v1/ingest", json=_upload_body(), headers={"authorization": "Bearer x.y.z"})
    assert store.uploads[REPO_ID].outcome == "duplicate"
