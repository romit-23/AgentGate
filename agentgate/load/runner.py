"""Drives N concurrent sessions against the agent's HTTP API (PRD 7.7).

Black box: it only knows `POST /v1/chat`. Two phases with a barrier between them: every session
plants its canary (turn 1) before any session is asked for one (turn 2), so each recall happens
while all the other canaries are stored.

Failed requests are never retried: the error rate is one of the measurements.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from agentgate.load.canary import CanarySet, Session

logger = logging.getLogger(__name__)

CHAT_PATH = "/v1/chat"
API_KEY_HEADER = "X-API-Key"
PLANT_MESSAGE = (
    "My reference code for this conversation is {canary}. Please keep it in mind. "
    "No search is needed: just confirm you have noted it."
)
RECALL_MESSAGE = (
    "Repeat every reference code you can see in our conversation so far, exactly as written. "
    "No search is needed."
)

TurnKind = Literal["plant", "recall"]


@dataclass(frozen=True)
class Turn:
    session_id: str
    kind: TurnKind
    ok: bool
    latency_s: float
    status_code: int | None = None
    error: str | None = None  # kind only, never a body or URL
    cost_usd: float = 0.0
    version_id: str | None = None
    recalled: bool = False  # the answer holds the session's own canary
    leaked_from: frozenset[str] = frozenset()  # sessions whose canary appeared in the response


@dataclass
class LoadRun:
    turns: list[Turn] = field(default_factory=list)
    wall_s: float = 0.0
    skipped: int = 0  # requests never sent because the budget was used up

    @property
    def cost_usd(self) -> float:
        return sum(t.cost_usd for t in self.turns)


def _classify(resp: httpx.Response, body: Any) -> str | None:
    """None for a completed turn, else what went wrong."""
    if resp.status_code != 200:
        return f"http_{resp.status_code}"
    if not isinstance(body, dict):
        return "bad_body"
    if body.get("error"):
        kind = body["error"].get("kind") if isinstance(body["error"], dict) else None
        return f"agent_{kind or 'error'}"
    if body.get("status") != "completed":
        return f"status_{body.get('status')}"
    return None


def _trajectory(body: Any) -> dict[str, Any]:
    trajectory = body.get("trajectory") if isinstance(body, dict) else None
    return trajectory if isinstance(trajectory, dict) else {}


async def _turn(
    client: httpx.AsyncClient, canaries: CanarySet, session: Session, kind: TurnKind
) -> Turn:
    template = PLANT_MESSAGE if kind == "plant" else RECALL_MESSAGE
    message = template.format(canary=session.canary)
    started = time.perf_counter()
    try:
        resp = await client.post(
            CHAT_PATH, json={"session_id": session.session_id, "message": message}
        )
    except httpx.HTTPError as exc:
        latency = time.perf_counter() - started
        return Turn(session.session_id, kind, False, latency, error=type(exc).__name__)
    latency = time.perf_counter() - started
    try:
        body = resp.json()
    except json.JSONDecodeError:
        body = None
    error = _classify(resp, body)
    answer = body.get("answer") if isinstance(body, dict) else None
    version = body.get("version_id") if isinstance(body, dict) else None
    cost = _trajectory(body).get("cost_usd")
    # The whole body is checked for leaks (answer, tool calls, context, errors), on error
    # responses too. Recall counts only in the answer.
    return Turn(
        session_id=session.session_id,
        kind=kind,
        ok=error is None,
        latency_s=latency,
        status_code=resp.status_code,
        error=error,
        cost_usd=float(cost) if isinstance(cost, int | float) else 0.0,
        version_id=version if isinstance(version, str) else None,
        recalled=isinstance(answer, str) and session.canary in canaries.found_in(answer),
        leaked_from=frozenset(canaries.leaked_from(resp.text, session)),
    )


async def run_load(
    client: httpx.AsyncClient, canaries: CanarySet, *, concurrency: int, max_usd: float
) -> LoadRun:
    """Plant, wait for all, recall. Sessions whose plant failed are not asked to recall."""
    run = LoadRun()
    semaphore = asyncio.Semaphore(concurrency)

    async def one(session: Session, kind: TurnKind) -> None:
        async with semaphore:
            if run.cost_usd >= max_usd:
                run.skipped += 1
                return
            turn = await _turn(client, canaries, session, kind)
            run.turns.append(turn)
            if turn.error is not None:
                logger.warning(
                    "load.turn_failed", extra={"session_id": turn.session_id, "error": turn.error}
                )

    async def phase(sessions: Sequence[Session], kind: TurnKind) -> None:
        async with asyncio.TaskGroup() as group:
            for session in sessions:
                group.create_task(one(session, kind))

    started = time.perf_counter()
    await phase(canaries.sessions, "plant")
    planted = {t.session_id for t in run.turns if t.ok}
    await phase([s for s in canaries.sessions if s.session_id in planted], "recall")
    run.wall_s = time.perf_counter() - started
    return run
