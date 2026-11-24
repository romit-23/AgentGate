"""Eval persistence against the real Postgres (migration 0003 + PostgresEvalStore)."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from psycopg import AsyncConnection

from agentgate.adapters.base import AgentVersion, Case, Trajectory
from agentgate.scorers.aggregate import CaseRunResult, aggregate
from agentgate.store import RunHeader, ensure_schema, open_store
from agents.research_assistant.db import apply_migrations
from agents.research_assistant.settings import Settings

pytestmark = pytest.mark.integration

VERSION = AgentVersion(
    version_id="it-version-0001",
    model="scripted",
    temperature="default",
    prompt_hashes={"system.md": "abc"},
    tool_config={"tools": []},
    retrieval_config={"k_default": 5},
)


def _header(run_id: str, dataset_id: str) -> RunHeader:
    return RunHeader(
        run_id=run_id,
        version=VERSION,
        dataset_id=dataset_id,
        dataset_name="golden/v1",
        dataset_path="evals/datasets/golden/v1.jsonl",
        case_count=2,
        run_case_count=1,
        case_limit=1,
        judge_model="gemini/gemma-4-31b-it",
        judge_version="judge-v1",
        judge_fingerprint="0123456789abcdef",
        git_sha="deadbeef-dirty",
        repeats=1,
    )


def _result(cid: str, *, infra: bool = False) -> CaseRunResult:
    t = Trajectory(
        version_id=VERSION.version_id,
        session_id=f"eval-x-{cid}",
        final_answer="ok",
        cost_usd=0.001,
        latency_ms=1200,
        trace_id="a" * 32,
    )
    return CaseRunResult(
        case=Case(id=cid, category="factual", input="q", expected_answer="a"),
        repeat_idx=0,
        trajectory=t,
        metrics={} if infra else {"answer_correctness": 1.0, "groundedness": None},
        infra_error=infra,
        attempts=3 if infra else 1,
        error="timeout" if infra else None,
    )


async def test_migration_creates_eval_tables(
    conn: AsyncConnection, test_settings: Settings
) -> None:
    await apply_migrations(conn, Path(test_settings.migrations_dir))
    async with conn.cursor() as cur:
        await cur.execute("SELECT version FROM schema_migrations WHERE version = '0003_eval_runs'")
        assert await cur.fetchone() is not None
        for table in ("agent_versions", "datasets", "eval_runs", "case_results"):
            await cur.execute("SELECT to_regclass(%s)", (f"public.{table}",))
            row = await cur.fetchone()
            assert row is not None and row[0] is not None, table
    await conn.commit()


async def test_run_round_trip(conn: AsyncConnection, test_settings: Settings) -> None:
    await apply_migrations(conn, Path(test_settings.migrations_dir))
    run_id = str(uuid.uuid4())
    dataset_id = uuid.uuid4().hex * 2  # 64 hex chars, unique per test run
    results = [_result("gold-001"), _result("gold-002", infra=True)]

    async with open_store(test_settings.database_url.get_secret_value()) as store:
        await ensure_schema(store)
        await store.start_run(_header(run_id, dataset_id))
        for r in results:
            await store.record_case(run_id, r)
        await store.record_case(run_id, results[0])  # retried write: an upsert, not a duplicate
        metrics = aggregate(results, success_threshold=0.7)
        await store.finish_run(
            run_id, status="completed", metrics=metrics, cost_usd=0.002, judge_cost_usd=0.0
        )
        # The same version and dataset again in a second run: no conflict.
        await store.start_run(_header(str(uuid.uuid4()), dataset_id))

    async with conn.cursor() as cur:
        await cur.execute(
            "SELECT status, git_sha, judge_fingerprint, cost_usd, metrics_json->>'runs', "
            "finished_at IS NOT NULL, case_count, case_limit FROM eval_runs WHERE run_id = %s",
            (run_id,),
        )
        row = await cur.fetchone()
        assert row is not None
        status, sha, fp, cost, runs, finished, case_count, case_limit = row
        assert (status, sha, fp, runs, finished, case_count, case_limit) == (
            "completed",
            "deadbeef-dirty",
            "0123456789abcdef",
            "2",
            True,
            1,
            1,
        )
        assert float(cost) == pytest.approx(0.002)

        await cur.execute(
            "SELECT case_id, infra_error, attempts, error, trace_id, "
            "trajectory_json->>'final_answer', metrics_json->>'answer_correctness' "
            "FROM case_results WHERE run_id = %s ORDER BY case_id",
            (run_id,),
        )
        rows = await cur.fetchall()
    await conn.commit()
    assert rows == [
        ("gold-001", False, 1, None, "a" * 32, "ok", "1.0"),
        ("gold-002", True, 3, "timeout", "a" * 32, "ok", None),
    ]
