"""Rate limits (ADR 0014, phase 5), counted in Postgres because the app keeps no memory between
requests on Vercel (D5). Fixed windows, one row per bucket, key and window (`rate_limits`).

What is limited, and why there and not earlier:
- Sign-in: callbacks that would reach GitHub, per client address (`SIGN_IN`). A callback is
  counted only once its `state` has passed the cookie and signature checks, so junk requests
  cost nothing, and a client that loops start -> callback with fresh states (each one makes the
  app call GitHub's token endpoint) is stopped. `/auth/github/start` itself does no work beyond
  signing a state, so it isn't counted: a counter there would cost more than the route.
- Uploads: per client address and per repository (`UPLOAD_ADDRESS`, `UPLOAD_REPO`), counted
  after the OIDC token is verified and before the repository is looked up. Anyone can mint
  valid tokens for a repository of their own, and refused uploads (too large, not the format)
  still write the repository's last attempt for the setup checklist; these bound both. Junk
  tokens never reach the database. The per-repository storage limits (`UploadLimits`) still
  apply on top.
- Webhooks aren't counted: a delivery without GitHub's signature is refused before any
  database work, so the only requests that reach the database come from GitHub.

Addresses: on Vercel, `x-forwarded-for` (`WEB_CLIENT_IP_HEADER`), which Vercel sets from the
connection and overwrites, so a client can't choose its own. Anywhere else the setting stays
unset and the socket's address is used: a forwarded header nobody overwrites would let anyone
pick a fresh bucket per request. IPv6 addresses are grouped by /64, the block one subscriber
usually gets. Keys are HMAC-SHA256 of the address, with a key derived from the database URL,
truncated to 16 bytes; the address itself is never stored or logged.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
from dataclasses import dataclass

from fastapi import Request

from web.store import RateLimitStore


@dataclass(frozen=True)
class Limit:
    bucket: str
    per_window: int
    window_s: int


SIGN_IN = Limit("sign-in", 20, 600)
UPLOAD_ADDRESS = Limit("upload-address", 120, 3600)
UPLOAD_REPO = Limit("upload-repo", 120, 3600)

UNKNOWN = "unknown"  # no usable address: one shared bucket


def client_address(request: Request, header: str | None) -> str:
    """The client's address as a bucket name: an IPv4 address, an IPv6 /64, or `UNKNOWN`."""
    raw = request.headers.get(header, "") if header else ""
    if header is None and request.client is not None:
        raw = request.client.host
    first = raw.split(",", 1)[0].strip()
    try:
        ip = ipaddress.ip_address(first)
    except ValueError:
        return UNKNOWN
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.IPv6Network((ip, 64), strict=False))
    return str(ip)


class Limiter:
    def __init__(self, secret: bytes, address_header: str | None = None) -> None:
        self._key = hmac.new(secret, b"agentgate rate limits v1", hashlib.sha256).digest()
        self.address_header = address_header

    def key(self, value: str) -> bytes:
        return hmac.new(self._key, value.encode(), hashlib.sha256).digest()[:16]

    def address_key(self, request: Request) -> bytes:
        return self.key("address:" + client_address(request, self.address_header))

    async def check(self, store: RateLimitStore, *checks: tuple[Limit, bytes]) -> int | None:
        """Count this request in each limit. None when every limit still has room, else the
        seconds until the longest-blocked one opens again (for `Retry-After`)."""
        wait: int | None = None
        for limit, key in checks:
            hits, left_s = await store.hit(limit.bucket, key, limit.window_s)
            if hits > limit.per_window:
                wait = max(wait or 0, left_s)
        return wait
