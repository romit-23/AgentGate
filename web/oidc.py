"""Who is uploading: a GitHub Actions OIDC token, verified (ADR 0014, D2).

The action asks GitHub for a token whose audience is this app's origin and sends it as a bearer
token. A valid one proves the request comes from a workflow run in the repository it names
(`repository_id`), so users create no secret. Checked here: an RS256 signature by one of
GitHub's published keys, the issuer, the audience, and `exp` / `nbf` / `iat` with a minute of
leeway. Which repository may upload is the caller's business (`web/ingest.py`).

GitHub's key set is cached in the process for an hour and fetched again early when a token names
a key we don't have. Whatever happens, it is fetched at most once a minute, one fetch at a time,
so tokens naming made-up keys can't make the server call GitHub over and over. It's public
data, so losing the cache on a cold start costs one fetch and changes nothing else. Nothing here
logs a token.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
import jwt

log = logging.getLogger(__name__)

ISSUER = "https://token.actions.githubusercontent.com"
JWKS_URL = f"{ISSUER}/.well-known/jwks"
LEEWAY_S = 60
JWKS_TTL_S = 3600
MIN_REFRESH_S = 60
MAX_TOKEN_CHARS = 8192
REPOSITORY_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
REQUIRED = ["exp", "iat", "nbf", "iss", "aud", "repository_id", "repository"]


class OidcError(Exception):
    """The token isn't a valid GitHub Actions token for us. The message names the reason for
    the server's log, never the token."""


@dataclass(frozen=True)
class ActionsIdentity:
    repository_id: int
    repository: str  # owner/name, as of this run
    run_id: str | None
    event_name: str | None


class KeySource(Protocol):
    async def fetch(self) -> dict[str, Any]:
        """GitHub's JWKS document."""
        ...


class HttpKeySource:
    def __init__(self, url: str = JWKS_URL, transport: httpx.AsyncBaseTransport | None = None):
        self.url = url
        self._transport = transport

    async def fetch(self) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=5.0, transport=self._transport) as http:
            r = await http.get(self.url)
        r.raise_for_status()
        body = r.json()
        if not isinstance(body, dict):
            raise ValueError("JWKS is not an object")
        return body


class ActionsTokenVerifier:
    def __init__(
        self,
        audience: str,
        keys: KeySource | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.audience = audience
        self._source = keys or HttpKeySource()
        self._clock = clock
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at: float | None = None  # last successful fetch
        self._attempted_at: float | None = None  # last fetch, successful or not
        self._lock = asyncio.Lock()

    async def verify(self, token: str) -> ActionsIdentity:
        if not token or len(token) > MAX_TOKEN_CHARS:
            raise OidcError("missing or oversized token")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise OidcError("not a JWT") from None
        kid = header.get("kid")
        if header.get("alg") != "RS256" or not isinstance(kid, str):
            raise OidcError("not an RS256 token with a key id")
        key = await self._key(kid)
        try:
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                audience=self.audience,
                issuer=ISSUER,
                leeway=LEEWAY_S,
                options={"require": REQUIRED},
            )
        except jwt.PyJWTError as e:
            raise OidcError(f"rejected: {type(e).__name__}") from None
        repo_id, repo = str(claims["repository_id"]), str(claims["repository"])
        if not repo_id.isdigit() or len(repo_id) > 20 or not REPOSITORY_RE.fullmatch(repo):
            raise OidcError("unexpected repository claims")
        run_id, event = claims.get("run_id"), claims.get("event_name")
        return ActionsIdentity(
            repository_id=int(repo_id),
            repository=repo,
            run_id=str(run_id) if run_id is not None else None,
            event_name=str(event) if event is not None else None,
        )

    async def _key(self, kid: str) -> jwt.PyJWK:
        if self._should_refresh(kid, self._clock()):
            async with self._lock:  # one fetch at a time; the rest wait for its keys
                now = self._clock()
                if self._should_refresh(kid, now):
                    await self._refresh(now)
        key = self._keys.get(kid)
        if key is None:
            raise OidcError("unknown signing key")
        return key

    def _should_refresh(self, kid: str, now: float) -> bool:
        if self._attempted_at is not None and now - self._attempted_at < MIN_REFRESH_S:
            return False  # tried less than a minute ago, whatever the outcome
        stale = self._fetched_at is None or now - self._fetched_at > JWKS_TTL_S
        return stale or kid not in self._keys

    async def _refresh(self, now: float) -> None:
        self._attempted_at = now
        try:
            doc = await self._source.fetch()
        except (httpx.HTTPError, ValueError) as e:
            # Keep the keys we have: GitHub being slow shouldn't reject tokens they can verify.
            log.warning("GitHub's OIDC keys couldn't be fetched: %s", type(e).__name__)
            return
        keys = {}
        for k in doc.get("keys", []):
            if not (
                isinstance(k, dict) and isinstance(k.get("kid"), str) and k.get("kty") == "RSA"
            ):
                continue
            try:
                keys[k["kid"]] = jwt.PyJWK(k, algorithm="RS256")
            except jwt.PyJWTError:
                log.warning("skipped a malformed key in GitHub's OIDC key set")
        if keys:
            self._keys, self._fetched_at = keys, now
