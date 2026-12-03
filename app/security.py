"""API key auth and per-IP rate limiting for the agent routes (PRD section 11).

Both are deliberately simple and single-process: one shared key, in-memory counters.
Limits of this design are listed in docs/TODO.md.
"""

from __future__ import annotations

import hmac
import math
import time
from collections import deque
from collections.abc import Callable
from typing import Annotated, cast

from fastapi import Header, HTTPException, Request

from agents.research_assistant.settings import Settings
from app.settings import AppSettings

API_KEY_HEADER = "X-API-Key"
UNKNOWN_CLIENT = "unknown"


class RateLimiter:
    """Sliding-window counter per key (client IP)."""

    def __init__(
        self,
        limit: int,
        window_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        sweep_threshold: int = 10_000,
    ) -> None:
        self.limit = limit
        self.window_s = window_s
        self._clock = clock
        self._sweep_threshold = sweep_threshold
        self._hits: dict[str, deque[float]] = {}

    def _prune(self, hits: deque[float], now: float) -> None:
        while hits and hits[0] <= now - self.window_s:
            hits.popleft()

    def _sweep(self, now: float) -> None:
        for key in list(self._hits):
            self._prune(self._hits[key], now)
            if not self._hits[key]:
                del self._hits[key]

    def hit(self, key: str) -> float | None:
        """Record a request. Returns None if allowed, else seconds until a slot frees up."""
        now = self._clock()
        if len(self._hits) > self._sweep_threshold:
            self._sweep(now)
        hits = self._hits.setdefault(key, deque())
        self._prune(hits, now)
        if len(hits) >= self.limit:
            return hits[0] + self.window_s - now
        hits.append(now)
        return None

    def tracked_keys(self) -> int:
        return len(self._hits)


def get_app_settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


FLY_CLIENT_IP_HEADER = "Fly-Client-IP"


def client_ip(request: Request) -> str:
    """The client's address, for rate limiting.

    Behind Fly's proxy every request comes from the proxy, so with AGENTGATE_TRUST_FLY_CLIENT_IP
    the Fly-Client-IP header (set by the proxy) is used instead. Off by default: anywhere else the
    header is client-controlled.
    """
    settings = getattr(request.app.state, "app_settings", None)
    if isinstance(settings, AppSettings) and settings.agentgate_trust_fly_client_ip:
        forwarded = request.headers.get(FLY_CLIENT_IP_HEADER, "").strip()
        if forwarded:
            return forwarded[:64]
    return request.client.host if request.client else UNKNOWN_CLIENT


def serves_agent(request: Request) -> bool:
    settings = getattr(request.app.state, "app_settings", None)
    return not isinstance(settings, AppSettings) or settings.agentgate_serve_agent


async def require_agent(request: Request) -> None:
    """503 on a dashboard-only server (AGENTGATE_SERVE_AGENT=false): no agent runs there."""
    if not serves_agent(request):
        raise HTTPException(status_code=503, detail="the agent is not served on this server")


async def rate_limit(request: Request) -> None:
    limiter = cast(RateLimiter, request.app.state.rate_limiter)
    retry_after = limiter.hit(client_ip(request))
    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            detail="rate limit exceeded",
            headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
        )


async def require_api_key(
    request: Request,
    x_api_key: Annotated[str | None, Header(alias=API_KEY_HEADER)] = None,
) -> None:
    expected = get_app_settings(request).agentgate_api_key
    if expected is None or not expected.get_secret_value():
        # Fail closed: an unconfigured server must not run the agent for anyone.
        raise HTTPException(status_code=503, detail="API key not configured")
    supplied = (x_api_key or "").encode("utf-8")
    if not hmac.compare_digest(supplied, expected.get_secret_value().encode("utf-8")):
        raise HTTPException(
            status_code=401,
            detail="invalid or missing API key",
            headers={"WWW-Authenticate": API_KEY_HEADER},
        )
