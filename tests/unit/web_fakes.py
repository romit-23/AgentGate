"""Test doubles for the website's accounts: a scripted GitHub and an in-memory account store."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime

from web.github import GitHubError, GitHubUser
from web.store import MAX_SESSIONS_PER_USER, AccountStore, SignedIn, User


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
    opened: int = 0

    def open(self) -> AbstractAsyncContextManager[AccountStore]:
        @asynccontextmanager
        async def cm() -> AsyncIterator[AccountStore]:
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
