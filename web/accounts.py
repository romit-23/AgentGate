"""Accounts (ADR 0014, phase 2): GitHub sign-in, sessions, settings, sign out, delete. The
repository pages, `/app` included, are in `web/dashboards.py`.

Flow: `/auth/github/start` sets a short-lived cookie with a `state` and a PKCE verifier, then
sends the browser to GitHub. The state is a nonce and its issue time, signed with a key derived
from the App's client secret. `/auth/github/callback` checks that the state matches the cookie,
carries our signature and is under 10 minutes old, all before it calls GitHub. Then it
exchanges the code (with the verifier), reads the user's id, login and avatar and (phase 4) the
repositories they can access through the App, revokes the GitHub token, and creates a session
holding that repository list for 24 hours: a random token in an `__Host-` cookie (HttpOnly,
Secure, SameSite=Lax), its SHA-256 in the database. Sign-out and deletion delete the row, so the
session ends at once.

A session cookie that isn't shaped like one of our tokens never reaches the database. Every
POST reads its body (at most 4 KB) only after the session is found, then checks the session's
CSRF token (constant-time) and, when the browser sends one, the `Origin` header. Nothing here
logs a token, code or cookie. Callbacks that would call GitHub are rate-limited per client
address (phase 5, `web/limits.py`).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from web.body import read_capped
from web.github import GitHubError, GitHubOAuth, Grant, authorize_url
from web.limits import SIGN_IN, Limiter
from web.render import Page, render
from web.settings import WebSettings
from web.store import OpenStore, SignedIn, looks_like_token, new_token, token_hash

log = logging.getLogger(__name__)

SESSION_COOKIE = "__Host-agentgate_session"
OAUTH_COOKIE = "__Host-agentgate_oauth"
OAUTH_TTL_S = 600
MAX_FORM_BYTES = 4096
CLOCK_SKEW_S = 60  # a state "issued" this far in the future still counts (several servers)

SETTINGS = Page("/app/settings", "settings.html", "Settings · AgentGate", "", indexed=False)
NOTICE = Page("/auth", "notice.html", "AgentGate", "", indexed=False)


def _set_cookie(resp: Response, name: str, value: str, max_age: int) -> None:
    resp.set_cookie(
        name, value, max_age=max_age, path="/", secure=True, httponly=True, samesite="lax"
    )


def _clear_cookie(resp: Response, name: str) -> None:
    resp.delete_cookie(name, path="/", secure=True, httponly=True, samesite="lax")


def _no_store(resp: Response) -> Response:
    resp.headers["cache-control"] = "no-store"
    return resp


def _minutes(seconds: int) -> str:
    n = max(1, -(-seconds // 60))
    return "a minute" if n == 1 else f"{n} minutes"


def _now() -> int:
    return int(time.time())


def _state_key(client_secret: str) -> bytes:
    """The signing key for `state`, derived from the client secret: no extra secret to set."""
    return hmac.new(client_secret.encode(), b"agentgate oauth state v1", hashlib.sha256).digest()


def sign_state(key: bytes, nonce: str, issued: int) -> str:
    mac = hmac.new(key, f"{nonce}.{issued}".encode(), hashlib.sha256).digest()
    return f"{nonce}.{issued}.{base64.urlsafe_b64encode(mac).rstrip(b'=').decode()}"


def state_is_ours(key: bytes, state: str, now: int) -> bool:
    """Signed by us, and issued in the last `OAUTH_TTL_S` seconds."""
    nonce, _, rest = state.partition(".")
    issued, _, _ = rest.partition(".")
    if not (nonce and issued.isdigit()) or len(issued) > 12:
        return False
    expected = sign_state(key, nonce, int(issued))
    fresh = -CLOCK_SKEW_S <= now - int(issued) <= OAUTH_TTL_S
    return hmac.compare_digest(state.encode(), expected.encode()) and fresh


async def _read_form(request: Request) -> dict[str, str] | None:
    """The urlencoded body, or None past `MAX_FORM_BYTES`. One value per field."""
    body = await read_capped(request, MAX_FORM_BYTES)
    if body is None:
        return None
    fields = parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
    return {k: v[0] for k, v in fields.items()}


def router(
    cfg: WebSettings, github: GitHubOAuth, open_store: OpenStore, limiter: Limiter
) -> APIRouter:
    """The account routes. Only mounted when `cfg.accounts_live`."""
    client_id, secret = cfg.github_app_client_id, cfg.github_app_client_secret
    if not cfg.accounts_live or client_id is None or secret is None:
        raise ValueError("accounts aren't configured (WebSettings.accounts_live)")
    state_key = _state_key(secret.get_secret_value())
    r = APIRouter()

    def page(p: Page, status: int = 200, **extra: object) -> Response:
        return _no_store(HTMLResponse(render(p, cfg, **extra), status_code=status))

    def notice(status: int, heading: str, message: str, **extra: object) -> Response:
        resp = page(NOTICE, status, heading=heading, message=message, **extra)
        _clear_cookie(resp, OAUTH_COOKIE)
        return resp

    def session_token(request: Request) -> str | None:
        token = request.cookies.get(SESSION_COOKIE, "")
        return token if looks_like_token(token) else None

    async def signed_in(request: Request) -> SignedIn | None:
        token = session_token(request)
        if token is None:
            return None
        async with open_store() as store:
            return await store.signed_in(token_hash(token))

    def to_signin() -> Response:
        return _no_store(RedirectResponse(f"{cfg.web_site_url}/signin", status_code=303))

    def same_origin(request: Request) -> bool:
        """False only for a concrete other origin. Our `Referrer-Policy: no-referrer` makes
        browsers send `Origin: null` with our own form posts, and `null` proves nothing either
        way, so then the CSRF token alone decides."""
        origin = request.headers.get("origin")
        return origin in (None, "null") or origin == cfg.web_app_url

    def csrf_ok(fields: dict[str, str] | None, who: SignedIn) -> bool:
        sent = (fields or {}).get("csrf", "")
        return hmac.compare_digest(sent.encode(), who.csrf_token.encode())

    @r.get("/auth/github/start", include_in_schema=False)
    async def start() -> Response:
        state = sign_state(state_key, new_token(), _now())
        verifier = new_token()  # URL-safe base64: never contains ".", so the cookie splits
        url = authorize_url(client_id, cfg.callback_url, state, verifier)
        resp = RedirectResponse(url, status_code=303)
        _set_cookie(resp, OAUTH_COOKIE, f"{state}.{verifier}", OAUTH_TTL_S)
        return _no_store(resp)

    @r.get("/auth/github/callback", include_in_schema=False)
    async def callback(
        request: Request, code: str = "", state: str = "", error: str = ""
    ) -> Response:
        if error == "access_denied":
            return notice(
                400,
                "Sign-in cancelled",
                "GitHub didn't share your account with AgentGate, so nothing was created.",
                retry=True,
            )
        saved = request.cookies.get(OAUTH_COOKIE, "")
        expected, _, verifier = saved.rpartition(".")
        matches = hmac.compare_digest(state.encode(), expected.encode())
        if not (code and state and expected and verifier and matches) or not state_is_ours(
            state_key, state, _now()
        ):
            return notice(
                400,
                "Sign-in expired",
                "That sign-in link is old or was opened in another browser. Start again.",
                retry=True,
            )
        # Counted only now: a callback that got this far is the one that calls GitHub.
        async with open_store() as store:
            wait = await limiter.check(store, (SIGN_IN, limiter.address_key(request)))
        if wait is not None:
            resp = notice(
                429,
                "Too many sign-in attempts",
                f"Too many sign-ins from your network. Try again in {_minutes(wait)}.",
                retry=True,
            )
            resp.headers["retry-after"] = str(wait)
            return resp
        token = ""
        grants: list[Grant] | None = None
        try:
            token = await github.exchange(code, verifier, cfg.callback_url)
            gh = await github.user(token)
            try:
                # Asked now because the token is revoked below (phase 4, D4).
                grants = await github.accessible_repos(token)
            except GitHubError as e:
                # Signed in, but with no repositories until the next sign-in; /app says so.
                log.warning("GitHub repository list failed: %s", e)
        except GitHubError as e:
            log.warning("GitHub sign-in failed: %s", e)
            return notice(
                502, "GitHub didn't confirm the sign-in", "Try again in a moment.", retry=True
            )
        finally:
            if token:
                await github.revoke(token)  # the website keeps no GitHub token
        session = new_token()
        expires = datetime.now(UTC) + timedelta(days=cfg.web_session_days)
        async with open_store() as store:
            user = await store.upsert_user(gh.id, gh.login, gh.avatar_url)
            await store.create_session(user.id, token_hash(session), new_token(), expires)
            await store.save_access(token_hash(session), grants)
        resp = RedirectResponse("/app", status_code=303)
        _clear_cookie(resp, OAUTH_COOKIE)
        _set_cookie(resp, SESSION_COOKIE, session, cfg.web_session_days * 86400)
        return _no_store(resp)

    @r.get("/app/settings", include_in_schema=False)
    async def settings_page(request: Request) -> Response:
        who = await signed_in(request)
        if who is None:
            return to_signin()
        return page(SETTINGS, user=who.user, csrf=who.csrf_token)

    @r.post("/signout", include_in_schema=False)
    async def signout(request: Request) -> Response:
        token, who = session_token(request), await signed_in(request)
        if token is not None and who is not None:
            fields = await _read_form(request)
            if not (same_origin(request) and csrf_ok(fields, who)):
                return notice(
                    403,
                    "Not signed out",
                    "That request didn't come from this site. Use the Sign out button.",
                )
            async with open_store() as store:
                await store.delete_session(token_hash(token))
        # Same origin: CSP `form-action 'self'` also covers where a form's POST redirects.
        resp = RedirectResponse("/auth/signed-out", status_code=303)
        _clear_cookie(resp, SESSION_COOKIE)
        return _no_store(resp)

    @r.get("/auth/signed-out", include_in_schema=False)
    async def signed_out() -> Response:
        return notice(200, "You're signed out", "Your session has ended on this device.", home=True)

    @r.post("/app/settings/delete", include_in_schema=False)
    async def delete_account(request: Request) -> Response:
        who = await signed_in(request)
        if who is None:
            return to_signin()
        fields = await _read_form(request)
        if not (same_origin(request) and csrf_ok(fields, who)):
            return notice(
                403,
                "Not deleted",
                "That request didn't come from this site. Use the button in Settings.",
            )
        typed = (fields or {}).get("confirm", "").strip()
        if typed.casefold() != who.user.login.casefold():
            return page(
                SETTINGS,
                400,
                user=who.user,
                csrf=who.csrf_token,
                delete_error=f"Type {who.user.login} to confirm.",
            )
        async with open_store() as store:
            await store.delete_user(who.user.id)
        resp = notice(
            200,
            "Your account is deleted",
            "Your account and every session are gone. Sign in again any time to start a new one.",
            deleted=True,
        )
        _clear_cookie(resp, SESSION_COOKIE)
        return resp

    return r
