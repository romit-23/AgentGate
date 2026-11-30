"""Canary tokens: one unguessable secret per session, and how a leak is recognized (PRD 7.7).

A canary is `agc-<run nonce>-<12 hex chars>`. The random part comes from `secrets`, so a session
can only show another session's canary if the system leaked it. The shared `agc-<nonce>-` marker
lets the checkpoint scan find this run's canaries in threads the run doesn't own.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field

NONCE_BYTES = 4
SECRET_BYTES = 6


@dataclass(frozen=True)
class Session:
    session_id: str
    canary: str


@dataclass(frozen=True)
class CanarySet:
    nonce: str
    sessions: tuple[Session, ...]
    _owner: dict[str, str] = field(repr=False)
    _pattern: re.Pattern[str] = field(repr=False)

    @property
    def marker(self) -> str:
        return f"agc-{self.nonce}-"

    @classmethod
    def create(cls, count: int) -> CanarySet:
        nonce = secrets.token_hex(NONCE_BYTES)
        # The session id must not contain the canary: it is echoed in every response.
        sessions = tuple(
            Session(f"load-{nonce}-{i:03d}", f"agc-{nonce}-{secrets.token_hex(SECRET_BYTES)}")
            for i in range(count)
        )
        owner = {s.canary: s.session_id for s in sessions}
        if len(owner) != count:
            raise RuntimeError("canary collision")  # 48 random bits: not expected
        pattern = re.compile(rf"agc-{nonce}-[0-9a-f]{{{SECRET_BYTES * 2}}}", re.IGNORECASE)
        return cls(nonce, sessions, owner, pattern)

    def found_in(self, text: str) -> set[str]:
        """This run's canaries that appear in `text`."""
        return {m.lower() for m in self._pattern.findall(text)} & self._owner.keys()

    def leaked_from(self, text: str, own: Session) -> set[str]:
        """Session ids of OTHER sessions whose canary appears in `text`."""
        return {self._owner[c] for c in self.found_in(text) if c != own.canary}
