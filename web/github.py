"""GitHub App user sign-in (ADR 0014, D1): the three calls the website makes to GitHub.

1. Send the browser to `authorize_url` (with `state` and a PKCE challenge).
2. Exchange the returned code for a user token, then read who the user is.
3. Revoke the token: phase 2 needs only the id, login and avatar, so the website keeps no
   GitHub token at all.

The App asks for no permissions beyond Metadata (read), so the token can't read code either.
Unit tests use a fake with the same protocol; nothing here runs in them.
"""

from __future__ import annotations

import base64
import hashlib
import logging
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlencode

import httpx

log = logging.getLogger(__name__)

AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
TOKEN_URL = "https://github.com/login/oauth/access_token"  # noqa: S105 (a URL)
API = "https://api.github.com"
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


class GitHubOAuth(Protocol):
    async def exchange(self, code: str, verifier: str, redirect_uri: str) -> str: ...

    async def user(self, token: str) -> GitHubUser: ...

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
        async with self._http() as http:
            r = await http.post(TOKEN_URL, data=data, headers={"Accept": "application/json"})
        # GitHub answers 200 with {"error": ...} for a bad or reused code.
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        token = body.get("access_token")
        if r.status_code != 200 or not isinstance(token, str) or not token:
            raise GitHubError(f"code exchange failed: {r.status_code} {body.get('error', '')}")
        return token

    async def user(self, token: str) -> GitHubUser:
        async with self._http() as http:
            r = await http.get(
                f"{API}/user", headers={**HEADERS, "Authorization": f"Bearer {token}"}
            )
        if r.status_code != 200:
            raise GitHubError(f"reading the user failed: {r.status_code}")
        body = r.json()
        try:
            return GitHubUser(int(body["id"]), str(body["login"]), body.get("avatar_url"))
        except (KeyError, TypeError, ValueError) as e:
            raise GitHubError("unexpected user response") from e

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
