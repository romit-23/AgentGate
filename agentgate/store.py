"""Persistence of eval runs and per-case results (PRD section 9, migrations/0003_eval_runs.sql).

The gate core does not import the agent's db helpers: it opens its own small pool (no pgvector).
psycopg opens an implicit transaction on the first statement, so every write uses
`conn.transaction()` on a fresh pool connection (a real BEGIN/COMMIT).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Protocol

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel

from agentgate.adapters.base import AgentVersion
from agentgate.config import ConfigError
from agentgate.gate.data import CaseRow, RunData, StoredRun
from agentgate.scorers.aggregate import CaseRunResult, RunMetrics
from agentgate.validation.sample import StoredAnswer

RunStatus = Literal["running", "completed", "failed", "budget_exceeded"]
POOL_TIMEOUT_S = 5.0
POOL_OPEN_TIMEOUT_S = 10.0


class RunHeader(BaseModel):
    """Everything a run is traceable to, written before the first case runs."""

    run_id: str
    version: AgentVersion
    dataset_id: str
    dataset_name: str
    dataset_path: str
    case_count: int  # cases in the dataset file
    run_case_count: int  # cases this run covers
    case_limit: int | None = None  # `--limit` used; None = full dataset (only those are baselines)
    judge_model: str
    judge_version: str
    judge_fingerprint: str
    git_sha: str
    repeats: int


class EvalStore(Protocol):
    async def start_run(self, header: RunHeader) -> None: ...

    async def record_case(self, run_id: str, result: CaseRunResult) -> None: ...

    async def finish_run(
        self,
        run_id: str,
        *,
        status: RunStatus,
        metrics: RunMetrics,
        cost_usd: float,
        judge_cost_usd: float,
    ) -> None: ...


class CacheKey(BaseModel):
    """What a cached baseline run must match (PRD 7.5, plus repeats and full coverage)."""

    version_id: str
    dataset_id: str
    judge_fingerprint: str
    repeats: int
    case_count: int


class DecisionRecord(BaseModel):
    """One `gate_decisions` row (migrations/0005_gate_decisions.sql)."""

    decision_id: str
    baseline_run_id: str | None
    candidate_run_id: str | None
    baseline_ref: str | None
    candidate_ref: str | None
    verdict: str
    metric_deltas: list[dict[str, Any]]
    reasons: list[str]
    flipped_cases: list[dict[str, Any]]
    report: dict[str, Any]
    seed: int
    resamples: int
    pr_number: int | None
    git_sha: str


class GateStore(Protocol):
    """What the gate reads and writes (baseline cache, cost history, stored runs, verdicts)."""

    async def find_cached_run(self, key: CacheKey) -> str | None: ...

    async def cost_per_case_run(
        self, *, judge_fingerprint: str, dataset_id: str, version_id: str | None
    ) -> float | None: ...

    async def load_run(self, run_id: str) -> RunData: ...

    async def record_decision(self, record: DecisionRecord) -> None: ...


_INSERT_VERSION = """
INSERT INTO agent_versions (version_id, model, temperature, prompt_hashes, config_json)
VALUES (%s, %s, %s, %s, %s)
ON CONFLICT (version_id) DO NOTHING
"""
_INSERT_DATASET = """
INSERT INTO datasets (dataset_id, name, path, case_count)
VALUES (%s, %s, %s, %s)
ON CONFLICT (dataset_id) DO NOTHING
"""
_INSERT_RUN = """
INSERT INTO eval_runs (run_id, version_id, dataset_id, judge_model, judge_version,
                       judge_fingerprint, git_sha, repeats, case_count, case_limit, status)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'running')
"""
_UPSERT_CASE = """
INSERT INTO case_results (run_id, case_id, repeat_idx, metrics_json, trajectory_json,
                          trace_id, error, infra_error, attempts)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (run_id, case_id, repeat_idx) DO UPDATE SET
    metrics_json = EXCLUDED.metrics_json,
    trajectory_json = EXCLUDED.trajectory_json,
    trace_id = EXCLUDED.trace_id,
    error = EXCLUDED.error,
    infra_error = EXCLUDED.infra_error,
    attempts = EXCLUDED.attempts
"""
_FINISH_RUN = """
UPDATE eval_runs
SET status = %s, metrics_json = %s, cost_usd = %s, judge_cost_usd = %s, finished_at = now()
WHERE run_id = %s
"""


# Only complete, full-dataset runs are baselines (docs/TODO.md, M3 review).
_FIND_CACHED = """
SELECT run_id FROM eval_runs
WHERE version_id = %s AND dataset_id = %s AND judge_fingerprint = %s AND repeats = %s
  AND status = 'completed' AND case_limit IS NULL AND case_count = %s
ORDER BY finished_at DESC NULLS LAST
LIMIT 1
"""
_COST_HISTORY = """
SELECT (cost_usd + judge_cost_usd) / NULLIF(case_count * repeats, 0)
FROM eval_runs
WHERE judge_fingerprint = %s AND dataset_id = %s AND status = 'completed' AND case_limit IS NULL
  AND (%s::text IS NULL OR version_id = %s)
ORDER BY finished_at DESC NULLS LAST
LIMIT 1
"""
_LOAD_RUN = """
SELECT r.run_id, r.version_id, v.model, v.config_json -> 'retrieval_config' ->> 'embedding_model',
       r.dataset_id, r.judge_fingerprint, r.git_sha, r.repeats, r.case_count, r.case_limit,
       r.status, r.cost_usd, r.judge_cost_usd, r.metrics_json, r.finished_at
FROM eval_runs r JOIN agent_versions v USING (version_id)
WHERE r.run_id = %s
"""
_LOAD_ROWS = """
SELECT case_id, repeat_idx, metrics_json, infra_error, error, trace_id,
       (trajectory_json ->> 'latency_ms')::float,
       COALESCE((metrics_json ->> 'cost_usd')::float, (trajectory_json ->> 'cost_usd')::float, 0)
FROM case_results
WHERE run_id = %s
ORDER BY case_id, repeat_idx
"""
# Answers for judge validation: complete, full-dataset runs, infra errors left out.
_LOAD_ANSWERS = """
SELECT r.run_id, r.version_id, r.dataset_id, r.judge_fingerprint, c.case_id, c.repeat_idx,
       c.metrics_json, c.trajectory_json ->> 'final_answer',
       c.trajectory_json -> 'retrieved_context', c.trajectory_json -> 'tool_calls'
FROM case_results c JOIN eval_runs r USING (run_id)
WHERE r.run_id = %s AND r.status = 'completed' AND r.case_limit IS NULL AND NOT c.infra_error
ORDER BY c.case_id, c.repeat_idx
"""
_INSERT_DECISION = """
INSERT INTO gate_decisions (decision_id, baseline_run_id, candidate_run_id, baseline_ref,
                            candidate_ref, verdict, metric_deltas_json, reasons, flipped_cases,
                            report_json, seed, resamples, pr_number, git_sha)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


def _money(value: float) -> Decimal:
    return Decimal(str(round(value, 6)))


class PostgresEvalStore:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool

    async def start_run(self, header: RunHeader) -> None:
        v = header.version
        config = {
            "tool_config": v.tool_config,
            "retrieval_config": v.retrieval_config,
            "code_hash": v.code_hash,
        }
        async with self.pool.connection(timeout=POOL_TIMEOUT_S) as conn, conn.transaction():
            await conn.execute(
                _INSERT_VERSION,
                (v.version_id, v.model, v.temperature, Jsonb(v.prompt_hashes), Jsonb(config)),
            )
            await conn.execute(
                _INSERT_DATASET,
                (header.dataset_id, header.dataset_name, header.dataset_path, header.case_count),
            )
            await conn.execute(
                _INSERT_RUN,
                (
                    header.run_id,
                    v.version_id,
                    header.dataset_id,
                    header.judge_model,
                    header.judge_version,
                    header.judge_fingerprint,
                    header.git_sha,
                    header.repeats,
                    header.run_case_count,
                    header.case_limit,
                ),
            )

    async def record_case(self, run_id: str, result: CaseRunResult) -> None:
        t = result.trajectory
        async with self.pool.connection(timeout=POOL_TIMEOUT_S) as conn, conn.transaction():
            await conn.execute(
                _UPSERT_CASE,
                (
                    run_id,
                    result.case.id,
                    result.repeat_idx,
                    Jsonb(result.metrics),
                    Jsonb(t.model_dump(mode="json")) if t is not None else None,
                    t.trace_id if t is not None else None,
                    result.error,
                    result.infra_error,
                    result.attempts,
                ),
            )

    async def finish_run(
        self,
        run_id: str,
        *,
        status: RunStatus,
        metrics: RunMetrics,
        cost_usd: float,
        judge_cost_usd: float,
    ) -> None:
        async with self.pool.connection(timeout=POOL_TIMEOUT_S) as conn, conn.transaction():
            await conn.execute(
                _FINISH_RUN,
                (
                    status,
                    Jsonb(metrics.model_dump(mode="json")),
                    _money(cost_usd),
                    _money(judge_cost_usd),
                    run_id,
                ),
            )

    # --- gate (GateStore) ----------------------------------------------------------------------

    async def find_cached_run(self, key: CacheKey) -> str | None:
        params = (
            key.version_id,
            key.dataset_id,
            key.judge_fingerprint,
            key.repeats,
            key.case_count,
        )
        async with self.pool.connection(timeout=POOL_TIMEOUT_S) as conn:
            cur = await conn.execute(_FIND_CACHED, params)
            row = await cur.fetchone()
        return str(row[0]) if row else None

    async def cost_per_case_run(
        self, *, judge_fingerprint: str, dataset_id: str, version_id: str | None
    ) -> float | None:
        params = (judge_fingerprint, dataset_id, version_id, version_id)
        async with self.pool.connection(timeout=POOL_TIMEOUT_S) as conn:
            cur = await conn.execute(_COST_HISTORY, params)
            row = await cur.fetchone()
        return float(row[0]) if row and row[0] is not None else None

    async def load_run(self, run_id: str) -> RunData:
        try:
            uuid.UUID(run_id)
        except ValueError:
            raise ConfigError(f"not a run id: {run_id!r} (use the full uuid)") from None
        async with self.pool.connection(timeout=POOL_TIMEOUT_S) as conn:
            cur = await conn.execute(_LOAD_RUN, (run_id,))
            head = await cur.fetchone()
            if head is None:
                raise ConfigError(f"eval run {run_id} not found")
            cur = await conn.execute(_LOAD_ROWS, (run_id,))
            rows = await cur.fetchall()
        return RunData(run=_stored_run(head), rows=[_case_row(r) for r in rows])

    async def load_answers(self, run_ids: list[str]) -> list[StoredAnswer]:
        """The scored answers of complete runs, for judge validation."""
        answers: list[StoredAnswer] = []
        async with self.pool.connection(timeout=POOL_TIMEOUT_S) as conn:
            for run_id in dict.fromkeys(run_ids):
                try:
                    uuid.UUID(run_id)
                except ValueError:
                    raise ConfigError(f"not a run id: {run_id!r} (use the full uuid)") from None
                cur = await conn.execute(_LOAD_ANSWERS, (run_id,))
                rows = await cur.fetchall()
                if not rows:
                    raise ConfigError(f"eval run {run_id} not found, incomplete, or limited")
                answers.extend(_stored_answer(r) for r in rows)
        return answers

    async def record_decision(self, record: DecisionRecord) -> None:
        async with self.pool.connection(timeout=POOL_TIMEOUT_S) as conn, conn.transaction():
            await conn.execute(
                _INSERT_DECISION,
                (
                    record.decision_id,
                    record.baseline_run_id,
                    record.candidate_run_id,
                    record.baseline_ref,
                    record.candidate_ref,
                    record.verdict,
                    Jsonb(record.metric_deltas),
                    Jsonb(record.reasons),
                    Jsonb(record.flipped_cases),
                    Jsonb(record.report),
                    record.seed,
                    record.resamples,
                    record.pr_number,
                    record.git_sha,
                ),
            )


def _stored_run(row: tuple[Any, ...]) -> StoredRun:
    metrics: dict[str, Any] = row[13] or {}
    finished: datetime | None = row[14]
    return StoredRun(
        run_id=str(row[0]),
        version_id=row[1],
        model=row[2],
        embedding_model=row[3],
        dataset_id=row[4],
        judge_fingerprint=row[5],
        git_sha=row[6],
        repeats=row[7],
        case_count=row[8],
        case_limit=row[9],
        status=row[10],
        cost_usd=float(row[11]),
        judge_cost_usd=float(row[12]),
        judge_error_rate=float(metrics.get("judge_error_rate") or 0.0),
        finished_at=finished.isoformat() if finished is not None else None,
    )


def _stored_answer(row: tuple[Any, ...]) -> StoredAnswer:
    return StoredAnswer(
        run_id=str(row[0]),
        version_id=row[1],
        dataset_id=row[2],
        judge_fingerprint=row[3],
        case_id=row[4],
        repeat_idx=row[5],
        metrics=row[6] or {},
        answer=row[7] or "",
        retrieved_context=row[8] or [],
        tool_calls=row[9] or [],
    )


def _case_row(row: tuple[Any, ...]) -> CaseRow:
    latency_ms: float | None = row[6]
    return CaseRow(
        case_id=row[0],
        repeat_idx=row[1],
        metrics=row[2] or {},
        infra_error=row[3],
        error=row[4],
        trace_id=row[5],
        latency_s=latency_ms / 1000 if latency_ms is not None else None,
        cost_usd=float(row[7]),
    )


@asynccontextmanager
async def open_store(database_url: str) -> AsyncIterator[PostgresEvalStore]:
    pool = AsyncConnectionPool(database_url, min_size=1, max_size=2, open=False)
    try:
        await pool.open(wait=True, timeout=POOL_OPEN_TIMEOUT_S)
        yield PostgresEvalStore(pool)
    finally:
        await pool.close()


async def ensure_schema(store: PostgresEvalStore) -> None:
    async with store.pool.connection(timeout=POOL_TIMEOUT_S) as conn:
        cur = await conn.execute(
            "SELECT to_regclass('public.case_results'), to_regclass('public.gate_decisions')"
        )
        row = await cur.fetchone()
    if row is None or row[0] is None or row[1] is None:
        raise ConfigError("eval tables are missing: run `make migrate` first")
