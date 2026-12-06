"""Rate limits (web/limits.py) on sign-in and uploads, with the in-memory store's counters and
clock: no network, no database."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from starlette.requests import Request

from tests.unit.test_web_repos import REPO_ID, install
from tests.unit.web_fakes import FakeGitHub, FakeIssuer, MemoryStore
from web.app import create_app
from web.limits import SIGN_IN, UNKNOWN, UPLOAD_ADDRESS, UPLOAD_REPO, Limiter, client_address
from web.oidc import ActionsTokenVerifier
from web.settings import WebSettings

APP = "https://app.example.dev"
FWD = "x-forwarded-for"


def _settings(**overrides: object) -> WebSettings:
    values: dict[str, object] = {
        "web_site_url": "https://site.example.dev",
        "web_app_url": APP,
        "web_database_url": SecretStr("postgresql://unused"),
        "github_app_client_id": "Iv23li-client",
        "github_app_client_secret": SecretStr("not-a-real-secret"),
        "github_app_webhook_secret": SecretStr("whsec-test-only"),
        "web_client_ip_header": FWD,
    }
    values.update(overrides)
    return WebSettings(_env_file=None, **values)  # type: ignore[arg-type]


@pytest.fixture
def store() -> MemoryStore:
    return MemoryStore()


@pytest.fixture
def github() -> FakeGitHub:
    return FakeGitHub()


@pytest.fixture
def issuer() -> FakeIssuer:
    return FakeIssuer(APP)


@pytest.fixture
def client(store: MemoryStore, github: FakeGitHub, issuer: FakeIssuer) -> TestClient:
    app = create_app(
        _settings(),
        github=github,
        open_store=store.open,
        oidc=ActionsTokenVerifier(APP, keys=issuer),
    )
    return TestClient(app, base_url=APP, follow_redirects=False)


def _request(headers: dict[str, str], host: str | None = "203.0.113.9") -> Request:
    scope: dict[str, Any] = {
        "type": "http",
        "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
        "client": (host, 50000) if host else None,
    }
    return Request(scope)


# --- addresses ------------------------------------------------------------------------------


def test_the_address_comes_from_the_configured_header_only() -> None:
    spoofed = {FWD: "198.51.100.7"}
    assert client_address(_request(spoofed), None) == "203.0.113.9"
    assert client_address(_request(spoofed), FWD) == "198.51.100.7"
    assert client_address(_request({FWD: "198.51.100.7, 10.0.0.1"}), FWD) == "198.51.100.7"
    # The header is configured but missing: one shared bucket, never the proxy's own address.
    assert client_address(_request({}), FWD) == UNKNOWN
    assert client_address(_request({FWD: "not-an-ip"}), FWD) == UNKNOWN
    assert client_address(_request({}, host=None), None) == UNKNOWN


def test_ipv6_clients_share_a_bucket_per_64() -> None:
    a = client_address(_request({FWD: "2001:db8:1:2:aaaa::1"}), FWD)
    b = client_address(_request({FWD: "2001:db8:1:2:bbbb::9"}), FWD)
    c = client_address(_request({FWD: "2001:db8:1:3::1"}), FWD)
    assert a == b == "2001:db8:1:2::/64" and c != a
    assert client_address(_request({FWD: "::ffff:192.0.2.1"}), FWD) == "192.0.2.1"


def test_keys_are_keyed_hashes_never_the_address() -> None:
    one, two = Limiter(b"database-url-1"), Limiter(b"database-url-2")
    key = one.key("address:198.51.100.7")
    assert len(key) == 16 and b"198.51" not in key
    assert key == one.key("address:198.51.100.7") != two.key("address:198.51.100.7")


def test_the_header_setting_is_a_header_name() -> None:
    for bad in ("x-forwarded-for\r\nx-evil", "x forwarded", "a" * 65):
        with pytest.raises(ValidationError):
            _settings(web_client_ip_header=bad)


# --- sign-in --------------------------------------------------------------------------------


def _callback(client: TestClient, address: str, state: str | None = None) -> Any:
    start = client.get("/auth/github/start")
    good = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    return client.get(
        "/auth/github/callback",
        params={"code": "good-code", "state": state or good},
        headers={FWD: address},
    )


def test_sign_ins_are_limited_per_address(
    client: TestClient, store: MemoryStore, github: FakeGitHub
) -> None:
    for _ in range(SIGN_IN.per_window):
        assert _callback(client, "198.51.100.7").status_code == 303
    calls = len(github.calls)
    r = _callback(client, "198.51.100.7")
    assert r.status_code == 429 and "Too many sign-in attempts" in r.text
    assert 1 <= int(r.headers["retry-after"]) <= SIGN_IN.window_s
    assert r.headers["cache-control"] == "no-store"
    assert len(github.calls) == calls  # GitHub never asked
    # Another address isn't affected, and the window passing lets the first one in again.
    assert _callback(client, "198.51.100.8").status_code == 303
    store.now += SIGN_IN.window_s
    assert _callback(client, "198.51.100.7").status_code == 303


def test_callbacks_that_fail_the_state_check_cost_nothing(
    client: TestClient, store: MemoryStore
) -> None:
    for _ in range(SIGN_IN.per_window + 5):
        assert _callback(client, "198.51.100.7", state="forged.1.x").status_code == 400
    assert store.hits == {}


# --- uploads --------------------------------------------------------------------------------


def _attempt(client: TestClient, issuer: FakeIssuer, address: str, **claims: Any) -> Any:
    token = issuer.token(**claims)
    return client.post(
        "/api/v1/ingest",
        json={},  # not the format: a refused upload still counts as an attempt
        headers={"authorization": f"Bearer {token}", FWD: address},
    )


def test_upload_attempts_are_limited_per_repository(
    client: TestClient, store: MemoryStore, issuer: FakeIssuer
) -> None:
    install(client)
    for i in range(UPLOAD_REPO.per_window):  # from many addresses: the repository is the key
        assert _attempt(client, issuer, f"198.51.100.{i % 200}").status_code == 422
    store.uploads.clear()
    r = _attempt(client, issuer, "192.0.2.50")
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
    assert REPO_ID not in store.uploads  # refused before the attempt was written
    store.now += UPLOAD_REPO.window_s
    assert _attempt(client, issuer, "192.0.2.50").status_code == 422


def test_upload_attempts_are_limited_per_address(
    client: TestClient, store: MemoryStore, issuer: FakeIssuer
) -> None:
    install(client)
    for i in range(UPLOAD_ADDRESS.per_window):  # one address, many repositories of its own
        rid = str(10_000 + i)
        r = _attempt(client, issuer, "198.51.100.7", repository_id=rid)
        assert r.status_code == 403  # no App there: refused, and remembered
    assert _attempt(client, issuer, "198.51.100.7").status_code == 429
    assert _attempt(client, issuer, "198.51.100.8").status_code == 422


def test_junk_tokens_and_webhooks_never_touch_the_counters(
    client: TestClient, store: MemoryStore
) -> None:
    for _ in range(5):
        r = client.post(
            "/api/v1/ingest", json={}, headers={"authorization": "Bearer junk", FWD: "192.0.2.1"}
        )
        assert r.status_code == 401
        r = client.post("/api/v1/github/webhook", content=b"{}", headers={FWD: "192.0.2.1"})
        assert r.status_code == 401
    install(client)
    assert store.hits == {}
