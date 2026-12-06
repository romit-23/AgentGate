"""Test doubles for the website: a scripted GitHub, an in-memory store with the same rules as
`PostgresStore` (sessions, repositories, results, and which repositories a session may see),
and GitHub's OIDC issuer."""

from __future__ import annotations

import json
import math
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

from web.github import GitHubError, GitHubUser, Grant
from web.oidc import ISSUER
from web.store import (
    ACCESS_TTL,
    MAX_SESSIONS_PER_USER,
    GateResult,
    HistoryRow,
    Installation,
    Repo,
    RepoAccess,
    RepoCard,
    SaveOutcome,
    SignedIn,
    StoredDecision,
    UploadLimits,
    UploadOutcome,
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
    fail_repos: bool = False
    grants: list[Grant] = field(default_factory=list)  # what `accessible_repos` answers
    exchanges: list[tuple[str, str, str]] = field(default_factory=list)
    revoked: list[str] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)  # the order of calls made with the token

    async def exchange(self, code: str, verifier: str, redirect_uri: str) -> str:
        self.exchanges.append((code, verifier, redirect_uri))
        if code != self.code:
            raise GitHubError("code exchange failed: 200 bad_verification_code")
        return self.token

    async def user(self, token: str) -> GitHubUser:
        self.calls.append("user")
        if self.fail_user or token != self.token:
            raise GitHubError("reading the user failed: 401")
        return self.who

    async def accessible_repos(self, token: str) -> list[Grant]:
        self.calls.append("repos")
        if self.fail_repos or token != self.token or token in self.revoked:
            raise GitHubError("listing repositories failed: 401")
        return list(self.grants)

    async def revoke(self, token: str) -> None:
        self.calls.append("revoke")
        self.revoked.append(token)


@dataclass
class _Session:
    user_id: int
    csrf_token: str
    expires_at: datetime
    access_until: datetime | None = None
    grants: dict[int, int] = field(default_factory=dict)  # repository id -> installation id


@dataclass
class _Upload:
    at: datetime
    outcome: str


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
    uploads: dict[int, _Upload] = field(default_factory=dict)  # repository id -> last attempt
    # Rate limits: (bucket, key, window start) -> hits, on a clock tests can move.
    hits: dict[tuple[str, bytes, int], int] = field(default_factory=dict)
    now: float = 1_000_000.0
    opened: int = 0

    def open(self) -> AbstractAsyncContextManager[WebStore]:
        @asynccontextmanager
        async def cm() -> AsyncIterator[WebStore]:
            self.opened += 1
            yield self

        return cm()

    async def hit(self, bucket: str, key: bytes, window_s: int) -> tuple[int, int]:
        start = int(self.now // window_s * window_s)
        n = self.hits.get((bucket, key, start), 0) + 1
        self.hits[(bucket, key, start)] = n
        return n, max(1, math.ceil(start + window_s - self.now))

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
        return SignedIn(self.users[s.user_id], s.csrf_token, s.access_until)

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

    async def record_upload(self, repository_id: int, outcome: UploadOutcome) -> None:
        if repository_id in self.repos:
            self.uploads[repository_id] = _Upload(datetime.now(UTC), outcome)

    # --- what a signed-in user sees ---------------------------------------------------------

    async def save_access(self, id_hash: bytes, grants: Sequence[Grant] | None) -> None:
        s = self.sessions.get(id_hash)
        if s is None:
            return
        s.access_until = None if grants is None else datetime.now(UTC) + ACCESS_TTL
        s.grants = {} if grants is None else {g.repository_id: g.installation_id for g in grants}

    def _visible(self, id_hash: bytes) -> list[int]:
        """The same rule as PostgresStore's `_VISIBLE` join."""
        s, now = self.sessions.get(id_hash), datetime.now(UTC)
        if s is None or s.expires_at <= now or s.access_until is None or s.access_until <= now:
            return []
        return [
            rid
            for rid, iid in s.grants.items()
            if rid in self.repos and self.repos[rid][1] == iid and iid in self.installations
        ]

    def _card(self, rid: int) -> RepoCard:
        repo, iid = self.repos[rid]
        mine = sorted(
            (r for (k, _), (r, _) in self.results.items() if k == rid),
            key=lambda r: (r.decided_at, str(r.decision_id)),
            reverse=True,
        )
        upload = self.uploads.get(rid)
        return RepoCard(
            repository_id=rid,
            full_name=repo.full_name,
            private=repo.private,
            suspended=iid in self.suspended,
            results=len(mine),
            latest_verdict=mine[0].verdict if mine else None,
            latest_at=mine[0].decided_at if mine else None,
            last_upload_at=upload.at if upload else None,
            last_upload_outcome=upload.outcome if upload else None,
        )

    async def visible_repos(self, id_hash: bytes) -> list[RepoCard]:
        cards = [self._card(rid) for rid in self._visible(id_hash)]
        cards.sort(key=lambda c: c.full_name.lower())
        cards.sort(key=lambda c: c.latest_at or datetime.min.replace(tzinfo=UTC), reverse=True)
        return cards

    async def visible_repo(self, id_hash: bytes, full_name: str) -> RepoCard | None:
        cards = await self.visible_repos(id_hash)
        return next((c for c in cards if c.full_name.lower() == full_name.lower()), None)

    def _results(self, id_hash: bytes, repository_id: int) -> list[tuple[GateResult, datetime]]:
        if repository_id not in self._visible(id_hash):
            return []
        mine = [v for (rid, _), v in self.results.items() if rid == repository_id]
        # Newest first, ties broken by decision id ascending (as PostgresStore orders them).
        mine.sort(key=lambda v: str(v[0].decision_id))
        mine.sort(key=lambda v: v[0].decided_at, reverse=True)
        return mine

    async def history(
        self, id_hash: bytes, repository_id: int, limit: int, offset: int
    ) -> list[HistoryRow]:
        rows = self._results(id_hash, repository_id)[offset : offset + limit]
        return [
            HistoryRow(
                decision_id=r.decision_id,
                pr_number=r.pr_number,
                head_sha=r.head_sha,
                verdict=r.verdict,
                decided_at=r.decided_at,
                metrics=list(r.report.get("verdict", {}).get("metrics", [])),
                candidate_cost_usd=r.report.get("candidate", {}).get("cost_usd"),
            )
            for r, _ in rows
        ]

    async def decision(
        self, id_hash: bytes, repository_id: int, decision_id: UUID
    ) -> StoredDecision | None:
        for r, received in self._results(id_hash, repository_id):
            if r.decision_id == decision_id:
                return StoredDecision(
                    decision_id=r.decision_id,
                    pr_number=r.pr_number,
                    head_sha=r.head_sha,
                    base_sha=r.base_sha,
                    verdict=r.verdict,
                    decided_at=r.decided_at,
                    received_at=received,
                    run_id=r.run_id,
                    report=r.report,
                    runs=[run["run"] for run in r.runs if "run" in run],
                )
        return None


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
