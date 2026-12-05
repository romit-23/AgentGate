"""Website accounts (web/accounts.py): GitHub sign-in, sessions, CSRF, sign out, delete account.

GitHub and Postgres are fakes (tests/unit/web_fakes.py); no network.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from tests.unit.web_fakes import FakeGitHub, MemoryStore
from web.accounts import OAUTH_COOKIE, SESSION_COOKIE
from web.app import create_app
from web.github import pkce_challenge
from web.settings import WebSettings
from web.store import token_hash

APP = "https://app.example.dev"
SITE = "https://site.example.dev"


def _settings(**overrides: object) -> WebSettings:
    values: dict[str, object] = {
        "web_site_url": SITE,
        "web_app_url": APP,
        "web_database_url": SecretStr("postgresql://unused"),
        "github_app_client_id": "Iv23li-client",
        "github_app_client_secret": SecretStr("not-a-real-secret"),
        "github_app_slug": "agentgate-test",
    }
    values.update(overrides)
    return WebSettings(_env_file=None, **values)  # type: ignore[arg-type]


@pytest.fixture
def github() -> FakeGitHub:
    return FakeGitHub()


@pytest.fixture
def store() -> MemoryStore:
    return MemoryStore()


@pytest.fixture
def client(github: FakeGitHub, store: MemoryStore) -> TestClient:
    app = create_app(_settings(), github=github, open_store=store.open)
    return TestClient(app, base_url=APP, follow_redirects=False)


def _start(client: TestClient) -> tuple[str, str]:
    """Begin sign-in; returns (state, verifier) as GitHub and the cookie see them."""
    r = client.get("/auth/github/start")
    assert r.status_code == 303
    query = parse_qs(urlsplit(r.headers["location"]).query)
    state = query["state"][0]
    saved_state, _, verifier = client.cookies[OAUTH_COOKIE].partition(".")
    assert saved_state == state
    return state, verifier


def _sign_in(client: TestClient) -> str:
    state, _ = _start(client)
    r = client.get("/auth/github/callback", params={"code": "good-code", "state": state})
    assert r.status_code == 303 and r.headers["location"] == "/app"
    return client.cookies[SESSION_COOKIE]


def _csrf(html: str) -> str:
    m = re.search(r'name="csrf" value="([^"]+)"', html)
    assert m
    return m.group(1)


def test_start_sends_the_browser_to_github_with_state_and_pkce(client: TestClient) -> None:
    r = client.get("/auth/github/start")
    url = urlsplit(r.headers["location"])
    assert (url.scheme, url.netloc, url.path) == ("https", "github.com", "/login/oauth/authorize")
    q = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert q["client_id"] == "Iv23li-client"
    assert q["redirect_uri"] == f"{APP}/auth/github/callback"
    assert q["code_challenge_method"] == "S256"
    _, _, verifier = client.cookies[OAUTH_COOKIE].partition(".")
    assert q["code_challenge"] == pkce_challenge(verifier) != verifier
    assert "client_secret" not in r.headers["location"]
    cookie = r.headers["set-cookie"]
    for attr in ("HttpOnly", "Secure", "SameSite=lax", "Path=/", "Max-Age=600"):
        assert attr.lower() in cookie.lower()
    assert r.headers["cache-control"] == "no-store"


def test_pkce_challenge_matches_rfc_7636() -> None:
    # Appendix B of RFC 7636.
    verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
    assert pkce_challenge(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_sign_in_creates_a_user_and_a_server_side_session(
    client: TestClient, github: FakeGitHub, store: MemoryStore
) -> None:
    state, verifier = _start(client)
    r = client.get("/auth/github/callback", params={"code": "good-code", "state": state})
    assert r.status_code == 303 and r.headers["location"] == "/app"
    token = client.cookies[SESSION_COOKIE]
    # The verifier went to GitHub with the code; the GitHub token was revoked straight away.
    assert github.exchanges == [("good-code", verifier, f"{APP}/auth/github/callback")]
    assert github.revoked == [github.token]
    # Only the session's hash is stored, and it expires in 14 days.
    assert list(store.sessions) == [token_hash(token)]
    left = store.sessions[token_hash(token)].expires_at - datetime.now(UTC)
    assert timedelta(days=13, hours=23) < left <= timedelta(days=14)
    [user] = store.users.values()
    assert (user.github_id, user.login) == (4242, "octo-dev")
    cookies = r.headers.get_list("set-cookie")
    session_cookie = next(c for c in cookies if c.startswith(SESSION_COOKIE))
    for attr in ("httponly", "secure", "samesite=lax", "path=/", f"max-age={14 * 86400}"):
        assert attr in session_cookie.lower()
    assert any(c.startswith(OAUTH_COOKIE) and "max-age=0" in c.lower() for c in cookies)
    assert github.token not in str(r.headers) and github.token not in r.text


def test_signed_in_pages_show_the_user(client: TestClient) -> None:
    _sign_in(client)
    home = client.get("/app")
    assert home.status_code == 200 and home.headers["cache-control"] == "no-store"
    assert "octo-dev" in home.text and "No repositories yet" in home.text
    assert "https://github.com/apps/agentgate-test/installations/new" in home.text
    settings = client.get("/app/settings")
    assert settings.status_code == 200 and "Delete my account" in settings.text
    assert 'src="https://avatars.githubusercontent.com/u/4242"' in settings.text
    assert "https://avatars.githubusercontent.com" in settings.headers["content-security-policy"]


@pytest.mark.parametrize("path", ["/app", "/app/settings"])
def test_signed_out_visitors_go_to_the_sign_in_page(client: TestClient, path: str) -> None:
    r = client.get(path)
    assert r.status_code == 303 and r.headers["location"] == f"{SITE}/signin"
    client.cookies.set(SESSION_COOKIE, "made-up-token", domain="app.example.dev")
    assert client.get(path).headers["location"] == f"{SITE}/signin"


def test_callback_rejects_a_wrong_or_missing_state(client: TestClient, store: MemoryStore) -> None:
    _start(client)
    r = client.get("/auth/github/callback", params={"code": "good-code", "state": "forged"})
    assert r.status_code == 400 and "Sign-in expired" in r.text
    client.cookies.clear()
    r = client.get("/auth/github/callback", params={"code": "good-code", "state": "x"})
    assert r.status_code == 400
    assert store.users == {} and store.sessions == {}


def test_callback_handles_cancel_and_github_failures(
    client: TestClient, github: FakeGitHub, store: MemoryStore
) -> None:
    r = client.get("/auth/github/callback", params={"error": "access_denied", "state": "x"})
    assert r.status_code == 400 and "Sign-in cancelled" in r.text
    state, _ = _start(client)
    r = client.get("/auth/github/callback", params={"code": "stale", "state": state})
    assert r.status_code == 502 and github.revoked == []
    github.fail_user = True
    state, _ = _start(client)
    r = client.get("/auth/github/callback", params={"code": "good-code", "state": state})
    assert r.status_code == 502
    assert github.revoked == [github.token]  # revoked even though reading the user failed
    assert store.users == {}


def test_signing_in_again_updates_the_login_and_keeps_the_account(
    client: TestClient, github: FakeGitHub, store: MemoryStore
) -> None:
    _sign_in(client)
    github.who = type(github.who)(4242, "octo-renamed", None)
    client.cookies.clear()
    _sign_in(client)
    [user] = store.users.values()
    assert user.login == "octo-renamed" and len(store.sessions) == 2


def test_sign_out_ends_the_session_on_the_server(client: TestClient, store: MemoryStore) -> None:
    token = _sign_in(client)
    csrf = _csrf(client.get("/app/settings").text)
    r = client.post("/signout", data={"csrf": csrf}, headers={"origin": APP})
    assert r.status_code == 303 and r.headers["location"] == "/auth/signed-out"
    assert token_hash(token) not in store.sessions
    # The old cookie, replayed, no longer works.
    client.cookies.set(SESSION_COOKIE, token, domain="app.example.dev")
    assert client.get("/app").status_code == 303
    assert "signed out" in client.get("/auth/signed-out").text


def test_state_changes_need_the_csrf_token_and_our_origin(
    client: TestClient, store: MemoryStore
) -> None:
    token = _sign_in(client)
    csrf = _csrf(client.get("/app/settings").text)
    assert client.post("/signout", data={"csrf": "wrong"}).status_code == 403
    r = client.post("/signout", data={"csrf": csrf}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post(
        "/app/settings/delete",
        data={"csrf": "wrong", "confirm": "octo-dev"},
        headers={"origin": APP},
    )
    assert r.status_code == 403
    assert token_hash(token) in store.sessions and store.users


def test_delete_account_needs_the_login_typed_then_removes_everything(
    client: TestClient, store: MemoryStore
) -> None:
    _sign_in(client)
    csrf = _csrf(client.get("/app/settings").text)
    r = client.post("/app/settings/delete", data={"csrf": csrf, "confirm": "someone-else"})
    assert r.status_code == 400 and "Type octo-dev to confirm" in r.text and store.users
    r = client.post(
        "/app/settings/delete",
        data={"csrf": csrf, "confirm": "OCTO-DEV"},
        headers={"origin": APP},
    )
    assert r.status_code == 200 and "Your account is deleted" in r.text
    assert store.users == {} and store.sessions == {}
    assert any(
        c.startswith(SESSION_COOKIE) and "max-age=0" in c.lower()
        for c in r.headers.get_list("set-cookie")
    )


def test_a_null_origin_falls_back_to_the_csrf_token(client: TestClient, store: MemoryStore) -> None:
    """Browsers send `Origin: null` with our own forms (we set `Referrer-Policy: no-referrer`)."""
    _sign_in(client)
    csrf = _csrf(client.get("/app/settings").text)
    r = client.post("/signout", data={"csrf": "forged"}, headers={"origin": "null"})
    assert r.status_code == 403 and store.sessions
    r = client.post("/signout", data={"csrf": csrf}, headers={"origin": "null"})
    assert r.status_code == 303 and store.sessions == {}


def test_oversized_forms_are_not_trusted(client: TestClient, store: MemoryStore) -> None:
    _sign_in(client)
    r = client.post("/signout", content=b"csrf=" + b"x" * 5000, headers={"origin": APP})
    assert r.status_code == 403 and store.sessions


def test_accounts_are_off_until_fully_configured(store: MemoryStore) -> None:
    for missing in ("web_app_url", "web_database_url", "github_app_client_secret"):
        cfg = _settings(**{missing: None})
        assert not cfg.accounts_live
        app = create_app(cfg, github=FakeGitHub(), open_store=store.open)
        c = TestClient(app, base_url=APP, follow_redirects=False)
        assert c.get("/auth/github/start").status_code == 404
        assert c.get("/app").status_code == 404
        assert "disabled" in c.get("/signin").text


def test_sign_in_pages_link_to_the_app_when_live(client: TestClient) -> None:
    for path in ("/signin", "/signup"):
        html = client.get(path).text
        assert f'href="{APP}/auth/github/start"' in html and "COMING SOON" not in html


def test_public_pages_never_open_the_database(client: TestClient, store: MemoryStore) -> None:
    for path in ("/", "/signin", "/signup", "/privacy", "/terms", "/nope"):
        client.get(path)
    assert store.opened == 0
