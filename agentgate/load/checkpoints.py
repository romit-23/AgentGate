"""Looks for canaries in the agent's stored conversation state (PRD 7.7: "output or checkpoint").

Reads the checkpoint tables over plain SQL, so the gate still imports no agent framework. It only
fits agents that keep state in those tables (LangGraph's Postgres checkpointer; values are
uncompressed msgpack, so a byte search finds a canary).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

import psycopg

from agentgate.config import ConfigError
from agentgate.load.canary import CanarySet

CONNECT_TIMEOUT_S = 10

# Every place conversation state is stored, as (thread_id, bytes).
_STATE = """
SELECT thread_id, blob AS data FROM checkpoint_blobs WHERE blob IS NOT NULL
UNION ALL
SELECT thread_id, blob FROM checkpoint_writes
UNION ALL
SELECT thread_id, convert_to(checkpoint::text || metadata::text, 'UTF8') FROM checkpoints
"""
_OWN_THREADS = f"SELECT thread_id, data FROM ({_STATE}) s WHERE thread_id = ANY(%s)"  # noqa: S608
_FOREIGN_THREADS = (
    f"SELECT DISTINCT thread_id FROM ({_STATE}) s "  # noqa: S608
    "WHERE thread_id <> ALL(%s) AND position(%s::bytea IN data) > 0"
)


@dataclass(frozen=True)
class CheckpointScan:
    threads: int  # the run's threads with any stored state
    own_found: int  # of those, threads holding their own canary (the scan's positive control)
    # thread -> sessions whose canary it wrongly holds
    leaks: dict[str, set[str]] = field(default_factory=dict)
    # threads outside this run that hold one of its canaries
    foreign_threads: tuple[str, ...] = ()


async def check_tables(database_url: str) -> None:
    """Fail before any paid request when the scan could not work."""
    try:
        conn = await psycopg.AsyncConnection.connect(
            database_url, connect_timeout=CONNECT_TIMEOUT_S
        )
        async with conn:
            cur = await conn.execute(
                "SELECT to_regclass('checkpoints'), to_regclass('checkpoint_blobs'), "
                "to_regclass('checkpoint_writes')"
            )
            row = await cur.fetchone()
    except psycopg.Error as exc:
        raise ConfigError(f"cannot reach the checkpoint database ({type(exc).__name__})") from None
    if row is None or None in row:
        raise ConfigError("no checkpoint tables found (or use --no-scan-checkpoints)")


async def scan(database_url: str, canaries: CanarySet) -> CheckpointScan:
    own = {s.session_id: s for s in canaries.sessions}
    texts: dict[str, list[str]] = defaultdict(list)
    try:
        conn = await psycopg.AsyncConnection.connect(
            database_url, connect_timeout=CONNECT_TIMEOUT_S
        )
        async with conn:
            cur = await conn.execute(_OWN_THREADS, (list(own),))
            async for thread_id, data in cur:
                # latin-1 maps every byte, so ASCII canaries survive inside binary data.
                texts[thread_id].append(bytes(data).decode("latin-1"))
            cur = await conn.execute(_FOREIGN_THREADS, (list(own), canaries.marker.encode("ascii")))
            foreign = tuple(sorted([str(r[0]) for r in await cur.fetchall()]))
    except psycopg.Error as exc:
        raise ConfigError(f"the checkpoint scan failed ({type(exc).__name__})") from None

    leaks: dict[str, set[str]] = {}
    own_found = 0
    for thread_id, parts in texts.items():
        session = own[thread_id]
        # Joined with a separator, so two values can't form a canary between them.
        text = "\n".join(parts)
        if session.canary in canaries.found_in(text):
            own_found += 1
        leaked = canaries.leaked_from(text, session)
        if leaked:
            leaks[thread_id] = leaked
    return CheckpointScan(len(texts), own_found, leaks, foreign)
