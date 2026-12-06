"""Test doubles for the website's accounts: a scripted GitHub and an in-memory account store."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any
from uuid import UUID

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from web.github import GitHubError, GitHubUser
from web.oidc import ISSUER
from web.store import (
    MAX_SESSIONS_PER_USER,
    GateResult,
    Installation,
    Repo,
    RepoAccess,
    SaveOutcome,
    SignedIn,
    UploadLimits,
    User,
    WebStore,
)


@dataclass
class FakeGitHub:
    """Accepts one code; records what it was asked, so tests can check PKCE and revocation."""

    code: str = "good-code"
    token: str = "ghu_fake_token"
    who: GitHubUser = GitHubUser(4242, "octo-dev", "https://avatars.githubusercontent.com/u/4242")
    fail_user: bool = False
    exchanges: list[tuple[str, str, str]] = field(default_factory=list)
    revoked: list[str] = field(default_factory=list)

    async def exchange(self, code: str, verifier: str, redirect_uri: str) -> str:
        self.exchanges.append((code, verifier, redirect_uri))
        if code != self.code:
            raise GitHubError("code exchange failed: 200 bad_verification_code")
        return self.token

    async def user(self, token: str) -> GitHubUser:
        if self.fail_user or token != self.token:
            raise GitHubError("reading the user failed: 401")
        return self.who

    async def revoke(self, token: str) -> None:
        self.revoked.append(token)


@dataclass
class _Session:
    user_id: int
    csrf_token: str
    expires_at: datetime


@dataclass
class MemoryStore:
    """The AccountStore protocol over dicts, with the same cascade and expiry rules."""

    users: dict[int, User] = field(default_factory=dict)
    sessions: dict[bytes, _Session] = field(default_factory=dict)
    installations: dict[int, Installation] = field(default_factory=dict)
    suspended: set[int] = field(default_factory=set)
    repos: dict[int, tuple[Repo, int]] = field(default_factory=dict)  # id -> (repo, installation)
    deliveries: set[str] = field(default_factory=set)
    deleted_installations: set[int] = field(default_factory=set)
    full: bool = False  # pretend the results table is at its size limit
    results: dict[tuple[int, UUID], tuple[GateResult, datetime]] = field(default_factory=dict)
    opened: int = 0

    def open(self) -> AbstractAsyncContextManager[WebStore]:
        @asynccontextmanager
        async def cm() -> AsyncIterator[WebStore]:
            self.opened += 1
            yield self

        return cm()

    async def upsert_user(self, github_id: int, login: str, avatar_url: str | None) -> User:
        existing = next((u for u in self.users.values() if u.github_id == github_id), None)
        uid = existing.id if existing else len(self.users) + 1
        created = existing.created_at if existing else datetime.now(UTC)
        user = User(uid, github_id, login, avatar_url, created)
        self.users[uid] = user
        return user

    async def create_session(
        self, user_id: int, id_hash: bytes, csrf_token: str, expires_at: datetime
    ) -> None:
        assert len(id_hash) == 32
        now = datetime.now(UTC)
        self.sessions = {k: s for k, s in self.sessions.items() if s.expires_at > now}
        self.sessions[id_hash] = _Session(user_id, csrf_token, expires_at)
        # Dicts keep insertion order, so the user's oldest sessions come first.
        mine = [k for k, s in self.sessions.items() if s.user_id == user_id]
        for k in mine[:-MAX_SESSIONS_PER_USER]:
            del self.sessions[k]

    async def signed_in(self, id_hash: bytes) -> SignedIn | None:
        s = self.sessions.get(id_hash)
        if s is None or s.expires_at <= datetime.now(UTC) or s.user_id not in self.users:
            return None
        return SignedIn(self.users[s.user_id], s.csrf_token)

    async def delete_session(self, id_hash: bytes) -> None:
        self.sessions.pop(id_hash, None)

    async def delete_user(self, user_id: int) -> None:
        self.users.pop(user_id, None)
        self.sessions = {k: s for k, s in self.sessions.items() if s.user_id != user_id}

    # --- repositories and results ---------------------------------------------------------

    def atomic(self) -> AbstractAsyncContextManager[None]:
        @asynccontextmanager
        async def cm() -> AsyncIterator[None]:
            yield

        return cm()

    async def first_delivery(self, delivery_id: str) -> bool:
        if delivery_id in self.deliveries:
            return False
        self.deliveries.add(delivery_id)
        return True

    async def save_installation(self, inst: Installation, repos: Sequence[Repo]) -> None:
        if inst.installation_id in self.deleted_installations:
            return
        self.installations[inst.installation_id] = inst
        for r in repos:
            self.repos[r.repository_id] = (r, inst.installation_id)

    async def set_suspended(self, inst: Installation, suspended: bool) -> None:
        await self.save_installation(inst, [])
        if inst.installation_id in self.installations:
            (self.suspended.add if suspended else self.suspended.discard)(inst.installation_id)

    async def delete_installation(self, installation_id: int) -> None:
        self.deleted_installations.add(installation_id)
        self.installations.pop(installation_id, None)
        self.suspended.discard(installation_id)
        gone = [rid for rid, (_, iid) in self.repos.items() if iid == installation_id]
        await self.remove_repos(installation_id, gone)

    async def remove_repos(self, installation_id: int, repository_ids: Sequence[int]) -> None:
        for rid in repository_ids:
            if rid in self.repos and self.repos[rid][1] == installation_id:
                del self.repos[rid]
                self.results = {k: v for k, v in self.results.items() if k[0] != rid}

    async def repo(self, repository_id: int) -> RepoAccess | None:
        if repository_id not in self.repos:
            return None
        r, iid = self.repos[repository_id]
        return RepoAccess(r.repository_id, r.full_name, iid, iid in self.suspended)

    async def rename_repo(self, repository_id: int, full_name: str) -> None:
        r, iid = self.repos[repository_id]
        self.repos[repository_id] = (Repo(r.repository_id, full_name, r.private), iid)

    async def save_result(self, result: GateResult, limits: UploadLimits) -> SaveOutcome:
        rid = result.repository_id
        key = (rid, result.decision_id)
        if key in self.results:
            return "duplicate"
        now = datetime.now(UTC)
        mine = sorted(
            ((at, k) for k, (_, at) in self.results.items() if k[0] == rid), key=lambda x: x[0]
        )
        hour = sum(1 for at, _ in mine if at > now - timedelta(hours=1))
        day = sum(1 for at, _ in mine if at > now - timedelta(days=1))
        if hour >= limits.per_hour or day >= limits.per_day:
            return "rate_limited"
        if self.full:
            return "full"
        self.results[key] = (result, now)
        for _, old in mine[: max(0, len(mine) + 1 - limits.kept_per_repo)]:
            del self.results[old]
        return "stored"


# --- GitHub Actions OIDC ------------------------------------------------------------------------


@cache
def _rsa_key(name: str) -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@dataclass
class FakeIssuer:
    """GitHub's OIDC issuer: signs tokens with a local RSA key and serves its JWKS."""

    audience: str
    kid: str = "key-1"
    fetches: int = 0
    down: bool = False

    async def fetch(self) -> dict[str, Any]:
        self.fetches += 1
        if self.down:
            raise httpx.ConnectError("down")
        jwk = json.loads(RSAAlgorithm.to_jwk(_rsa_key(self.kid).public_key()))
        return {"keys": [{**jwk, "kid": self.kid, "alg": "RS256", "use": "sig"}]}

    def token(self, *, key: str | None = None, alg: str = "RS256", **overrides: Any) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": ISSUER,
            "aud": self.audience,
            "iat": now,
            "nbf": now - 5,
            "exp": now + 300,
            "repository_id": "1296269",
            "repository": "octo-org/agent",
            "repository_owner_id": "4242",
            "run_id": "42",
            "event_name": "pull_request",
            "sub": "repo:octo-org/agent:pull_request",
        }
        claims.update(overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        signer = _rsa_key(key or self.kid)
        return jwt.encode(claims, signer, algorithm=alg, headers={"kid": self.kid})
