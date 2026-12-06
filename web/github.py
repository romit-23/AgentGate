"""GitHub App user sign-in (ADR 0014, D1): the three calls the website makes to GitHub.

1. Send the browser to `authorize_url` (with `state` and a PKCE challenge).
2. Exchange the returned code for a user token, then read who the user is and (phase 4) which
   repositories they can access through the App (`accessible_repos`).
3. Revoke the token: the website keeps no GitHub token at all. What it learned in step 2 is
   stored with the session and trusted for 24 hours; signing in again refreshes it.

The App asks for no permissions beyond Metadata (read), so the token can't read code either.
Unit tests use a fake with the same protocol; nothing here runs in them.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import time
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlencode

import httpx

log = logging.getLogger(__name__)

AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
TOKEN_URL = "https://github.com/login/oauth/access_token"  # noqa: S105 (a URL)
API = "https://api.github.com"
# Avatars are shown in an <img>; anything not on GitHub's avatar host is dropped (the CSP
# allows only that host anyway).
AVATAR_PREFIX = "https://avatars.githubusercontent.com/"
HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "agentgate-web",
}
TIMEOUT = httpx.Timeout(10.0)


class GitHubError(RuntimeError):
    """GitHub refused or failed. The message is safe to log: it never holds a token or code."""


@dataclass(frozen=True)
class GitHubUser:
    id: int
    login: str
    avatar_url: str | None


def pkce_challenge(verifier: str) -> str:
    """S256: base64url(sha256(verifier)) without padding (RFC 7636)."""
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def authorize_url(client_id: str, redirect_uri: str, state: str, verifier: str) -> str:
    query = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": pkce_challenge(verifier),
        "code_challenge_method": "S256",
        "allow_signup": "true",
    }
    return f"{AUTHORIZE_URL}?{urlencode(query)}"


@dataclass(frozen=True)
class Grant:
    """A repository the user can access through one of the App's installations."""

    repository_id: int
    installation_id: int


# Bounds on how much one sign-in reads from GitHub: at most this many installations, and this
# many repositories over all of them, 100 per page. Beyond them the list is cut short (logged).
MAX_INSTALLATIONS = 100
MAX_GRANTS = 1000
PAGE = 100
# And a time budget, so a user in many organisations can't push sign-in past the host's function
# limit (Vercel Hobby: 10 s by default). Past it, the list keeps what was read: fewer
# repositories, never more. Signing in again tries again.
LIST_BUDGET_S = 5.0
_clock = time.monotonic  # replaced in tests


class GitHubOAuth(Protocol):
    async def exchange(self, code: str, verifier: str, redirect_uri: str) -> str: ...

    async def user(self, token: str) -> GitHubUser: ...

    async def accessible_repos(self, token: str) -> list[Grant]:
        """The repositories GitHub says this user can access through the App's installations
        (`GET /user/installations`, then each one's repositories)."""
        ...

    async def revoke(self, token: str) -> None: ...


class HttpGitHub:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.client_id = client_id
        self._secret = client_secret
        self._transport = transport  # a mock transport in tests

    def _http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=TIMEOUT, transport=self._transport)

    async def exchange(self, code: str, verifier: str, redirect_uri: str) -> str:
        data = {
            "client_id": self.client_id,
            "client_secret": self._secret,
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        }
        try:
            async with self._http() as http:
                r = await http.post(TOKEN_URL, data=data, headers={"Accept": "application/json"})
        except httpx.HTTPError as e:
            raise GitHubError(f"code exchange failed: {type(e).__name__}") from None
        # GitHub answers 200 with {"error": ...} for a bad or reused code.
        body = _json_object(r)
        token = body.get("access_token")
        if r.status_code != 200 or not isinstance(token, str) or not token:
            raise GitHubError(f"code exchange failed: {r.status_code} {body.get('error', '')}")
        return token

    async def user(self, token: str) -> GitHubUser:
        try:
            async with self._http() as http:
                r = await http.get(
                    f"{API}/user", headers={**HEADERS, "Authorization": f"Bearer {token}"}
                )
        except httpx.HTTPError as e:
            raise GitHubError(f"reading the user failed: {type(e).__name__}") from None
        if r.status_code != 200:
            raise GitHubError(f"reading the user failed: {r.status_code}")
        body = _json_object(r)
        try:
            user_id, login = int(body["id"]), str(body["login"])
        except (KeyError, TypeError, ValueError) as e:
            raise GitHubError("unexpected user response") from e
        avatar = body.get("avatar_url")
        if not (isinstance(avatar, str) and avatar.startswith(AVATAR_PREFIX)):
            avatar = None
        return GitHubUser(user_id, login, avatar)

    async def _get_json(self, http: httpx.AsyncClient, url: str, token: str) -> dict[str, Any]:
        try:
            r = await http.get(url, headers={**HEADERS, "Authorization": f"Bearer {token}"})
        except httpx.HTTPError as e:
            raise GitHubError(f"listing repositories failed: {type(e).__name__}") from None
        if r.status_code != 200:
            raise GitHubError(f"listing repositories failed: {r.status_code}")
        return _json_object(r)

    async def accessible_repos(self, token: str) -> list[Grant]:
        grants: dict[int, Grant] = {}
        deadline = _clock() + LIST_BUDGET_S
        async with self._http() as http:
            body = await self._get_json(
                http, f"{API}/user/installations?per_page={MAX_INSTALLATIONS}", token
            )
            installations = _ids(body.get("installations"))
            if len(installations) >= MAX_INSTALLATIONS:
                log.warning("repository list cut short at %d installations", MAX_INSTALLATIONS)
            for installation_id in installations[:MAX_INSTALLATIONS]:
                page = 1
                while len(grants) < MAX_GRANTS:
                    if _clock() > deadline:
                        log.warning("repository list cut short after %.0f s", LIST_BUDGET_S)
                        return list(grants.values())[:MAX_GRANTS]
                    body = await self._get_json(
                        http,
                        f"{API}/user/installations/{installation_id}/repositories"
                        f"?per_page={PAGE}&page={page}",
                        token,
                    )
                    repos = _ids(body.get("repositories"))
                    for repository_id in repos:
                        grants.setdefault(repository_id, Grant(repository_id, installation_id))
                    if len(repos) < PAGE:
                        break
                    page += 1
        if len(grants) >= MAX_GRANTS:
            log.warning("repository list cut short at %d repositories", MAX_GRANTS)
        return list(grants.values())[:MAX_GRANTS]

    async def revoke(self, token: str) -> None:
        """Best effort: a token that fails to revoke still expires on its own (8 hours)."""
        try:
            async with self._http() as http:
                r = await http.request(
                    "DELETE",
                    f"{API}/applications/{self.client_id}/token",
                    json={"access_token": token},
                    headers=HEADERS,
                    auth=(self.client_id, self._secret),
                )
            if r.status_code != 204:
                log.warning("GitHub token revoke returned %s", r.status_code)
        except httpx.HTTPError as e:
            log.warning("GitHub token revoke failed: %s", type(e).__name__)


def _ids(items: object) -> list[int]:
    """The positive integer `id`s of a list of objects; anything else is skipped."""
    if not isinstance(items, list):
        return []
    out: list[int] = []
    for item in items:
        value = item.get("id") if isinstance(item, dict) else None
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            out.append(value)
    return out


def _json_object(r: httpx.Response) -> dict[str, Any]:
    """The response's JSON object, or {} for anything else (not JSON, malformed, a list)."""
    if not r.headers.get("content-type", "").startswith("application/json"):
        return {}
    try:
        body = r.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
