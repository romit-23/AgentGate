"""Webhooks and uploads on Postgres: the app with `PostgresStore` on a fresh website database
(web/sql/), a fake OIDC issuer and signed deliveries. Needs the compose Postgres (`make up`)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from pydantic import SecretStr

from agentgate.upload import build_payload
from tests.unit.upload_samples import demo_decision
from tests.unit.web_fakes import FakeIssuer
from web.app import create_app, postgres_store
from web.migrate import apply_web_migrations
from web.oidc import ActionsTokenVerifier
from web.settings import WebSettings
from web.webhooks import signature

pytestmark = pytest.mark.integration

APP = "https://app.example.dev"
SECRET = "whsec-integration"
REPO_ID, OTHER_ID, INSTALL = 1296269, 555, 77


@pytest.fixture
def client(web_url: str) -> TestClient:
    asyncio.run(apply_web_migrations(web_url))
    cfg = WebSettings(
        _env_file=None,
        web_site_url="https://site.example.dev",
        web_app_url=APP,
        web_database_url=SecretStr(web_url),
        github_app_webhook_secret=SecretStr(SECRET),
    )
    verifier = ActionsTokenVerifier(APP, keys=FakeIssuer(APP))
    app = create_app(cfg, open_store=postgres_store(web_url), oidc=verifier)
    return TestClient(app, base_url=APP)


def _rows(url: str, query: str) -> list[dict[str, Any]]:
    with psycopg.connect(url, row_factory=dict_row) as conn:
        return conn.execute(query).fetchall()


def _deliver(client: TestClient, event: str, payload: dict[str, Any], delivery: str) -> int:
    body = json.dumps(payload).encode()
    headers = {
        "x-github-event": event,
        "x-github-delivery": delivery,
        "x-hub-signature-256": signature(SECRET.encode(), body),
    }
    return client.post("/api/v1/github/webhook", content=body, headers=headers).status_code


def _installation(action: str, **extra: Any) -> dict[str, Any]:
    account = {"id": 4242, "login": "octo-org", "type": "Organization"}
    return {"action": action, "installation": {"id": INSTALL, "account": account}, **extra}


def _upload(client: TestClient, repository_id: int = REPO_ID) -> int:
    report, runs = demo_decision("top-k-1")
    body = build_payload(report, runs, pr_number=7, head_sha="c" * 40)
    token = FakeIssuer(APP).token(repository_id=str(repository_id))
    headers = {"authorization": f"Bearer {token}"}
    return client.post("/api/v1/ingest", json=body, headers=headers).status_code


def test_webhook_then_upload_stores_rows_under_the_right_repository(
    client: TestClient, web_url: str
) -> None:
    repos = [
        {"id": REPO_ID, "full_name": "octo-org/agent", "private": True},
        {"id": OTHER_ID, "full_name": "octo-org/other", "private": False},
    ]
    assert (
        _deliver(client, "installation", _installation("created", repositories=repos), "d1") == 200
    )
    assert (
        _deliver(client, "installation", _installation("created", repositories=repos), "d1") == 200
    )
    assert _rows(web_url, "SELECT count(*) AS n FROM webhook_deliveries")[0]["n"] == 1

    assert _upload(client) == 201
    assert _upload(client) == 200  # the same decision again: stored once
    [row] = _rows(
        web_url,
        "SELECT repository_id, pr_number, verdict, jsonb_array_length(runs) AS runs, "
        "report->'verdict'->>'verdict' AS report_verdict FROM gate_results",
    )
    assert row == {
        "repository_id": REPO_ID,
        "pr_number": 7,
        "verdict": "block",
        "runs": 4,
        "report_verdict": "block",
    }
    stored = _rows(web_url, "SELECT runs::text AS t FROM gate_results")[0]["t"]
    assert '"error"' not in stored

    assert _upload(client, repository_id=999) == 403  # no installation for that repository

    # Removing the repository from the App deletes its results; uninstalling deletes the rest.
    removed = _installation("removed", repositories_removed=[{"id": REPO_ID}])
    assert _deliver(client, "installation_repositories", removed, "d2") == 200
    assert _rows(web_url, "SELECT count(*) AS n FROM gate_results")[0]["n"] == 0
    assert _deliver(client, "installation", _installation("deleted"), "d3") == 200
    assert _rows(web_url, "SELECT count(*) AS n FROM repos")[0]["n"] == 0
