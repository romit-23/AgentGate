"""Persistence of eval runs and per-case results (PRD section 9, migrations/0003_eval_runs.sql).

The gate core does not import the agent's db helpers: it opens its own small pool (no pgvector).
psycopg opens an implicit transaction on the first statement, so every write uses
`conn.transaction()` on a fresh pool connection (a real BEGIN/COMMIT).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Literal, Protocol

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel

from agentgate.adapters.base import AgentVersion
from agentgate.config import ConfigError
from agentgate.scorers.aggregate import CaseRunResult, RunMetrics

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


def _money(value: float) -> Decimal:
    return Decimal(str(round(value, 6)))


class PostgresEvalStore:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool

    async def start_run(self, header: RunHeader) -> None:
        v = header.version
        config = {"tool_config": v.tool_config, "retrieval_config": v.retrieval_config}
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
        cur = await conn.execute("SELECT to_regclass('public.case_results')")
        row = await cur.fetchone()
    if row is None or row[0] is None:
        raise ConfigError("eval tables are missing: run `make migrate` first")
