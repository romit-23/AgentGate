"""Gate persistence against the real Postgres: baseline cache rules, run loading, decisions."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from psycopg import AsyncConnection

from agentgate.adapters.base import AgentVersion, Case, Trajectory
from agentgate.config import ConfigError
from agentgate.scorers.aggregate import CaseRunResult, aggregate
from agentgate.store import (
    CacheKey,
    DecisionRecord,
    PostgresEvalStore,
    RunHeader,
    RunStatus,
    ensure_schema,
    open_store,
)
from agents.research_assistant.settings import Settings

pytestmark = pytest.mark.integration

FP = "gatefp0000000000"


def _version(version_id: str) -> AgentVersion:
    return AgentVersion(
        version_id=version_id,
        model="scripted",
        temperature="default",
        prompt_hashes={"system.md": "abc"},
        tool_config={"tools": []},
        retrieval_config={"embedding_model": "openai/text-embedding-3-small"},
    )


def _header(run_id: str, version_id: str, dataset_id: str, **kw: object) -> RunHeader:
    fields: dict[str, object] = {
        "run_id": run_id,
        "version": _version(version_id),
        "dataset_id": dataset_id,
        "dataset_name": "golden/v1",
        "dataset_path": "evals/datasets/golden/v1.jsonl",
        "case_count": 2,
        "run_case_count": 2,
        "case_limit": None,
        "judge_model": "openai/gpt-5.2",
        "judge_version": "judge-v1",
        "judge_fingerprint": FP,
        "git_sha": "cafe" * 10,
        "repeats": 1,
    }
    fields.update(kw)
    return RunHeader.model_validate(fields)


def _result(cid: str, *, infra: bool = False) -> CaseRunResult:
    t = Trajectory(
        version_id="x",
        session_id=f"s-{cid}",
        final_answer="ok",
        cost_usd=0.004,
        latency_ms=2500,
        trace_id="b" * 32,
    )
    metrics: dict[str, float | None] = (
        {}
        if infra
        else {"answer_correctness": 0.9, "groundedness": None, "latency_s": 2.5, "cost_usd": 0.004}
    )
    return CaseRunResult(
        case=Case(id=cid, category="factual", input="q", expected_answer="a"),
        repeat_idx=0,
        trajectory=t,
        metrics=metrics,
        infra_error=infra,
        attempts=3 if infra else 1,
        error="timeout" if infra else None,
    )


async def _run(
    store: PostgresEvalStore,
    version_id: str,
    dataset_id: str,
    *,
    status: RunStatus = "completed",
    cost: float = 0.01,
    judge_cost: float = 0.03,
    **header: object,
) -> str:
    run_id = str(uuid.uuid4())
    await store.start_run(_header(run_id, version_id, dataset_id, **header))
    results = [_result("gold-001"), _result("gold-002", infra=True)]
    for r in results:
        await store.record_case(run_id, r)
    await store.finish_run(
        run_id,
        status=status,
        metrics=aggregate(results, success_threshold=0.7),
        cost_usd=cost,
        judge_cost_usd=judge_cost,
    )
    return run_id


def _key(version_id: str, dataset_id: str, **kw: object) -> CacheKey:
    fields: dict[str, object] = {
        "version_id": version_id,
        "dataset_id": dataset_id,
        "judge_fingerprint": FP,
        "repeats": 1,
        "case_count": 2,
    }
    fields.update(kw)
    return CacheKey.model_validate(fields)


async def test_migration_creates_gate_decisions(
    conn: AsyncConnection, test_settings: Settings
) -> None:
    async with conn.cursor() as cur:
        await cur.execute("SELECT to_regclass('public.gate_decisions')")
        row = await cur.fetchone()
        assert row is not None and row[0] is not None
    await conn.commit()
    assert (Path(test_settings.migrations_dir) / "0005_gate_decisions.sql").is_file()
    async with open_store(test_settings.database_url.get_secret_value()) as store:
        await ensure_schema(store)


async def test_cache_only_reuses_complete_full_runs(
    conn: AsyncConnection, test_settings: Settings
) -> None:
    ds = uuid.uuid4().hex * 2
    vid = f"v-{uuid.uuid4().hex[:12]}"
    async with open_store(test_settings.database_url.get_secret_value()) as store:
        assert await store.find_cached_run(_key(vid, ds)) is None
        await _run(store, vid, ds, status="budget_exceeded")
        await _run(store, vid, ds, status="failed")
        await _run(store, vid, ds, case_limit=1, run_case_count=1)
        await _run(store, vid, ds, repeats=3)
        await _run(store, vid, ds, judge_fingerprint="otherjudge000000")
        assert await store.find_cached_run(_key(vid, ds)) is None
        older = await _run(store, vid, ds)
        newer = await _run(store, vid, ds)
        assert older != newer
        assert await store.find_cached_run(_key(vid, ds)) == newer
        assert await store.find_cached_run(_key(vid, ds, repeats=3)) is not None
        assert await store.find_cached_run(_key(vid, ds, case_count=3)) is None
        assert await store.find_cached_run(_key("other-version", ds)) is None


async def test_cost_history_prefers_the_same_version(
    conn: AsyncConnection, test_settings: Settings
) -> None:
    ds = uuid.uuid4().hex * 2
    async with open_store(test_settings.database_url.get_secret_value()) as store:
        none_yet = await store.cost_per_case_run(
            judge_fingerprint=FP, dataset_id=ds, version_id=None
        )
        assert none_yet is None
        await _run(store, "v-cheap", ds, cost=0.02, judge_cost=0.02)  # $0.04 / 2 case-runs
        await _run(store, "v-dear", ds, cost=0.1, judge_cost=0.1)  # $0.20 / 2
        await _run(store, "v-dear", ds, status="failed", cost=9, judge_cost=9)  # never counted
        same = await store.cost_per_case_run(
            judge_fingerprint=FP, dataset_id=ds, version_id="v-cheap"
        )
        assert same == pytest.approx(0.02)
        newest = await store.cost_per_case_run(judge_fingerprint=FP, dataset_id=ds, version_id=None)
        assert newest == pytest.approx(0.1)
        unknown = await store.cost_per_case_run(
            judge_fingerprint=FP, dataset_id=ds, version_id="v-none"
        )
        assert unknown is None


async def test_load_run_round_trip(conn: AsyncConnection, test_settings: Settings) -> None:
    ds = uuid.uuid4().hex * 2
    async with open_store(test_settings.database_url.get_secret_value()) as store:
        run_id = await _run(store, "v-load", ds)
        data = await store.load_run(run_id)
    run = data.run
    assert (run.run_id, run.version_id, run.model) == (run_id, "v-load", "scripted")
    assert run.embedding_model == "openai/text-embedding-3-small"
    assert (run.dataset_id, run.judge_fingerprint) == (ds, FP)
    assert (run.status, run.repeats, run.case_count, run.case_limit) == ("completed", 1, 2, None)
    assert run.cost_usd == pytest.approx(0.01)
    assert run.judge_cost_usd == pytest.approx(0.03)
    assert run.judge_error_rate == 0.0
    assert run.finished_at is not None
    scored, infra = data.rows
    assert (scored.case_id, scored.infra_error, scored.error) == ("gold-001", False, None)
    assert scored.metrics["answer_correctness"] == pytest.approx(0.9)
    assert scored.latency_s == pytest.approx(2.5)
    assert scored.cost_usd == pytest.approx(0.004)
    assert scored.trace_id == "b" * 32
    # An infra timeout: latency and cost come from the stored trajectory.
    assert (infra.case_id, infra.infra_error, infra.error) == ("gold-002", True, "timeout")
    assert infra.metrics == {}
    assert infra.latency_s == pytest.approx(2.5)
    assert infra.cost_usd == pytest.approx(0.004)
    assert data.latencies() == {"gold-001": [2.5], "gold-002": [2.5]}


@pytest.mark.parametrize(
    ("run_id", "message"),
    [(str(uuid.uuid4()), "not found"), ("ebc985c0", "not a run id")],
)
async def test_load_run_errors(
    conn: AsyncConnection, test_settings: Settings, run_id: str, message: str
) -> None:
    async with open_store(test_settings.database_url.get_secret_value()) as store:
        with pytest.raises(ConfigError, match=message):
            await store.load_run(run_id)


async def test_record_decision(conn: AsyncConnection, test_settings: Settings) -> None:
    ds = uuid.uuid4().hex * 2
    decision_ids = [str(uuid.uuid4()), str(uuid.uuid4())]
    async with open_store(test_settings.database_url.get_secret_value()) as store:
        base = await _run(store, "v-dec", ds)
        cand = await _run(store, "v-dec", ds)
        for decision_id, cand_id, verdict in [
            (decision_ids[0], cand, "block"),
            (decision_ids[1], None, "no_verdict"),
        ]:
            await store.record_decision(
                DecisionRecord(
                    decision_id=decision_id,
                    baseline_run_id=base,
                    candidate_run_id=cand_id,
                    baseline_ref="main",
                    candidate_ref="feature",
                    verdict=verdict,
                    metric_deltas=[{"metric": "groundedness", "delta": -0.14}],
                    reasons=["groundedness: −0.14 is worse than −0.05"],
                    flipped_cases=[{"case_id": "gold-001"}],
                    report={"verdict": {"verdict": verdict}},
                    seed=20261127,
                    resamples=10_000,
                    pr_number=7 if cand_id else None,
                    git_sha="f" * 40,
                )
            )
    async with conn.cursor() as cur:
        await cur.execute(
            "SELECT verdict, candidate_run_id IS NULL, reasons->>0, pr_number, seed "
            "FROM gate_decisions WHERE decision_id = ANY(%s) ORDER BY verdict",
            ([uuid.UUID(d) for d in decision_ids],),
        )
        rows = await cur.fetchall()
    await conn.commit()
    assert rows == [
        ("block", False, "groundedness: −0.14 is worse than −0.05", 7, 20261127),
        ("no_verdict", True, "groundedness: −0.14 is worse than −0.05", None, 20261127),
    ]


async def test_load_answers_returns_scored_rows_of_complete_runs_only(
    test_settings: Settings, conn: AsyncConnection
) -> None:
    async with open_store(test_settings.database_url.get_secret_value()) as store:
        good = await _run(store, f"v-{uuid.uuid4().hex}", "answers-ds")
        answers = await store.load_answers([good, good])  # a repeated id is read once
        assert [a.case_id for a in answers] == ["gold-001"]  # the infra-error row is left out
        assert answers[0].answer == "ok"
        assert answers[0].judge_fingerprint == FP
        assert answers[0].metrics["answer_correctness"] == 0.9
        assert answers[0].retrieved_context == []

        failed = await _run(store, f"v-{uuid.uuid4().hex}", "answers-ds", status="failed")
        limited = await _run(store, f"v-{uuid.uuid4().hex}", "answers-ds", case_limit=2)
        for run_id in (failed, limited, str(uuid.uuid4()), "not-a-uuid"):
            with pytest.raises(ConfigError):
                await store.load_answers([run_id])
