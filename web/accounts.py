"""Accounts (ADR 0014, phase 2): GitHub sign-in, sessions, `/app`, settings, sign out, delete.

Flow: `/auth/github/start` sets a short-lived cookie with a random `state` and a PKCE verifier,
then sends the browser to GitHub. `/auth/github/callback` checks `state`, exchanges the code
(with the verifier), reads the user's id, login and avatar, revokes the GitHub token, and
creates a session: a random token in an `__Host-` cookie (HttpOnly, Secure, SameSite=Lax),
its SHA-256 in the database. Sign-out and deletion delete the row, so the session ends at once.

Every POST checks the session's CSRF token (constant-time) and, when the browser sends one,
the `Origin` header. Nothing here logs a token, code or cookie.
"""

from __future__ import annotations

import hmac
import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from web.github import GitHubError, GitHubOAuth, authorize_url
from web.render import Page, render
from web.settings import WebSettings
from web.store import AccountStore, SignedIn, new_token, token_hash

log = logging.getLogger(__name__)

SESSION_COOKIE = "__Host-agentgate_session"
OAUTH_COOKIE = "__Host-agentgate_oauth"
OAUTH_TTL_S = 600
MAX_FORM_BYTES = 4096

APP = Page("/app", "app.html", "Your repositories · AgentGate", "", indexed=False)
SETTINGS = Page("/app/settings", "settings.html", "Settings · AgentGate", "", indexed=False)
NOTICE = Page("/auth", "notice.html", "AgentGate", "", indexed=False)

OpenStore = Callable[[], AbstractAsyncContextManager[AccountStore]]


def _set_cookie(resp: Response, name: str, value: str, max_age: int) -> None:
    resp.set_cookie(
        name, value, max_age=max_age, path="/", secure=True, httponly=True, samesite="lax"
    )


def _clear_cookie(resp: Response, name: str) -> None:
    resp.delete_cookie(name, path="/", secure=True, httponly=True, samesite="lax")


def _no_store(resp: Response) -> Response:
    resp.headers["cache-control"] = "no-store"
    return resp


def router(cfg: WebSettings, github: GitHubOAuth, open_store: OpenStore) -> APIRouter:
    """The account routes. Only mounted when `cfg.accounts_live`."""
    client_id = cfg.github_app_client_id
    if not cfg.accounts_live or client_id is None:
        raise ValueError("accounts aren't configured (WebSettings.accounts_live)")
    r = APIRouter()

    def page(p: Page, status: int = 200, **extra: object) -> Response:
        return _no_store(HTMLResponse(render(p, cfg, **extra), status_code=status))

    def notice(status: int, heading: str, message: str, **extra: object) -> Response:
        resp = page(NOTICE, status, heading=heading, message=message, **extra)
        _clear_cookie(resp, OAUTH_COOKIE)
        return resp

    async def signed_in(request: Request) -> SignedIn | None:
        token = request.cookies.get(SESSION_COOKIE)
        if not token:
            return None
        async with open_store() as store:
            return await store.signed_in(token_hash(token))

    def to_signin() -> Response:
        return _no_store(RedirectResponse(f"{cfg.web_site_url}/signin", status_code=303))

    async def form(request: Request) -> dict[str, str] | None:
        """The urlencoded body, or None if it's too big. One value per field."""
        body = await request.body()
        if len(body) > MAX_FORM_BYTES:
            return None
        fields = parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
        return {k: v[0] for k, v in fields.items()}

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
        state, verifier = new_token(), new_token()  # URL-safe base64: never contains "."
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
        expected, _, verifier = saved.partition(".")
        if not (code and state and expected and verifier) or not hmac.compare_digest(
            state.encode(), expected.encode()
        ):
            return notice(
                400,
                "Sign-in expired",
                "That sign-in link is old or was opened in another browser. Start again.",
                retry=True,
            )
        token = ""
        try:
            token = await github.exchange(code, verifier, cfg.callback_url)
            gh = await github.user(token)
        except GitHubError as e:
            log.warning("GitHub sign-in failed: %s", e)
            return notice(
                502, "GitHub didn't confirm the sign-in", "Try again in a moment.", retry=True
            )
        finally:
            if token:
                await github.revoke(token)  # phase 2 keeps no GitHub token
        session = new_token()
        expires = datetime.now(UTC) + timedelta(days=cfg.web_session_days)
        async with open_store() as store:
            user = await store.upsert_user(gh.id, gh.login, gh.avatar_url)
            await store.create_session(user.id, token_hash(session), new_token(), expires)
        resp = RedirectResponse("/app", status_code=303)
        _clear_cookie(resp, OAUTH_COOKIE)
        _set_cookie(resp, SESSION_COOKIE, session, cfg.web_session_days * 86400)
        return _no_store(resp)

    @r.get("/app", include_in_schema=False)
    async def app_home(request: Request) -> Response:
        who = await signed_in(request)
        if who is None:
            return to_signin()
        install = (
            f"https://github.com/apps/{cfg.github_app_slug}/installations/new"
            if cfg.github_app_slug
            else None
        )
        return page(APP, user=who.user, csrf=who.csrf_token, install_url=install)

    @r.get("/app/settings", include_in_schema=False)
    async def settings_page(request: Request) -> Response:
        who = await signed_in(request)
        if who is None:
            return to_signin()
        return page(SETTINGS, user=who.user, csrf=who.csrf_token)

    @r.post("/signout", include_in_schema=False)
    async def signout(request: Request) -> Response:
        fields = await form(request)
        token = request.cookies.get(SESSION_COOKIE)
        if token:
            async with open_store() as store:
                who = await store.signed_in(token_hash(token))
                if who is not None and not (same_origin(request) and csrf_ok(fields, who)):
                    return notice(
                        403,
                        "Not signed out",
                        "That request didn't come from this site. Use the Sign out button.",
                    )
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
        fields = await form(request)
        token = request.cookies.get(SESSION_COOKIE)
        if not token:
            return to_signin()
        async with open_store() as store:
            who = await store.signed_in(token_hash(token))
            if who is None:
                return to_signin()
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
