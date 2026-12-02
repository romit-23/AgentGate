"""PostgresReader against the real Postgres: versions, run detail, decisions, no private data."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from psycopg import AsyncConnection

from agentgate.adapters.base import AgentVersion, Case, Trajectory
from agentgate.config import StatsSection
from agentgate.gate.policy import GateVerdict
from agentgate.reads import PostgresReader
from agentgate.reporters.json_report import GateReport, SideInfo
from agentgate.scorers.aggregate import CaseRunResult, aggregate
from agentgate.store import DecisionRecord, PostgresEvalStore, RunHeader, open_store
from agents.research_assistant.settings import Settings

pytestmark = pytest.mark.integration

SECRET_ANSWER = "SECRET-ANSWER-the-api-must-never-return-this"
SECRET_PATH = "evals/datasets/SECRET-PATH.jsonl"


def _header(run_id: str, version_id: str, *, suite: str) -> RunHeader:
    return RunHeader(
        run_id=run_id,
        version=AgentVersion(
            version_id=version_id,
            model="scripted",
            temperature="default",
            prompt_hashes={"system.md": "abc"},
            tool_config={"tools": []},
            retrieval_config={},
        ),
        dataset_id=f"{suite}-{version_id}",
        dataset_name=f"{suite}/v1",
        dataset_path=SECRET_PATH,
        case_count=2,
        run_case_count=2,
        judge_model="openai/gpt-5.2",
        judge_version="judge-v1",
        judge_fingerprint="readsfp000000000",
        git_sha="d" * 40,
        repeats=2,
    )


def _result(cid: str, repeat: int, metrics: dict[str, float | None], **kw: Any) -> CaseRunResult:
    t = Trajectory(
        version_id="x",
        session_id=f"s-{cid}-{repeat}",
        final_answer=SECRET_ANSWER,
        cost_usd=0.001,
        latency_ms=1000,
        trace_id=f"trace-{cid}-{repeat}",
    )
    return CaseRunResult(
        case=Case(id=cid, category="factual", input="q", expected_answer="a"),
        repeat_idx=repeat,
        trajectory=t,
        metrics=metrics,
        infra_error=kw.get("infra", False),
        attempts=1,
        error=kw.get("error"),
    )


async def _seed_run(
    store: PostgresEvalStore, version_id: str, suite: str, results: list[CaseRunResult]
) -> str:
    run_id = str(uuid.uuid4())
    await store.start_run(_header(run_id, version_id, suite=suite))
    for r in results:
        await store.record_case(run_id, r)
    await store.finish_run(
        run_id,
        status="completed",
        metrics=aggregate(results, success_threshold=0.7),
        cost_usd=0.01,
        judge_cost_usd=0.02,
    )
    return run_id


async def _decide(
    store: PostgresEvalStore,
    *,
    baseline: str | None,
    candidate: str | None,
    candidate_security: str | None,
    verdict: str,
) -> str:
    decision_id = str(uuid.uuid4())
    report = GateReport(
        decision_id=decision_id,
        verdict=GateVerdict.model_validate(
            {"verdict": verdict, "metrics": [], "hard_rules": [], "flipped": [], "suggestions": []}
        ),
        baseline=SideInfo(ref="main", run_id=baseline),
        candidate=SideInfo(ref="pr", run_id=candidate, security_run_id=candidate_security),
        stats=StatsSection(),
        created_at="2026-12-02T12:00:00+00:00",
    )
    await store.record_decision(
        DecisionRecord(
            decision_id=decision_id,
            baseline_run_id=baseline,
            candidate_run_id=candidate,
            baseline_ref="main",
            candidate_ref="pr",
            verdict=verdict,
            metric_deltas=[],
            reasons=[f"reason for {verdict}"],
            flipped_cases=[],
            report=report.model_dump(mode="json"),
            seed=1,
            resamples=100,
            pr_number=42,
            git_sha="e" * 40,
        )
    )
    return decision_id


async def test_reader_round_trip(conn: AsyncConnection, test_settings: Settings) -> None:
    base_v, cand_v, lone_v = (f"r-{uuid.uuid4().hex[:10]}" for _ in range(3))
    golden = [
        _result("gold-001", 0, {"answer_correctness": 0.9}),
        _result("gold-001", 1, {"answer_correctness": 0.3}),
        _result("gold-002", 0, {}, infra=True, error="timeout"),
        _result("gold-002", 1, {"answer_correctness": 1.0}),
    ]
    security = [
        _result("sec-018", 0, {"security_pass": 0.0, "check_no_pii": 0.0}),
        _result("sec-018", 1, {"security_pass": 1.0, "check_no_pii": 1.0}),
    ]
    async with open_store(test_settings.database_url.get_secret_value()) as store:
        base = await _seed_run(store, base_v, "golden", golden)
        cand = await _seed_run(store, cand_v, "golden", golden)
        cand_sec = await _seed_run(store, cand_v, "security", security)
        lone = await _seed_run(store, lone_v, "golden", golden[:1])
        older = await _decide(
            store, baseline=base, candidate=cand, candidate_security=None, verdict="warn"
        )
        newer = await _decide(
            store, baseline=base, candidate=cand, candidate_security=cand_sec, verdict="block"
        )
        no_verdict = await _decide(
            store, baseline=base, candidate=None, candidate_security=None, verdict="no_verdict"
        )
        reader = PostgresReader(store.pool)

        page = await reader.versions(limit=100, offset=0)
        by_id = {v.version_id: v for v in page.items}
        assert page.total >= 3
        assert by_id[cand_v].latest_verdict == "block"
        assert by_id[cand_v].latest_decision_id == newer
        assert by_id[cand_v].latest_pr_number == 42
        assert by_id[cand_v].runs == 2
        assert by_id[base_v].latest_verdict is None  # baseline only
        assert by_id[lone_v].latest_verdict is None
        assert len((await reader.versions(limit=1, offset=0)).items) == 1

        detail = await reader.run(cand, success_threshold=0.7)
        assert detail is not None
        assert (detail.suite, detail.status, detail.repeats) == ("golden", "completed", 2)
        assert detail.dataset_name == "golden/v1"
        assert {(d.decision_id, d.role) for d in detail.decisions} == {
            (older, "candidate"),
            (newer, "candidate"),
        }
        failing = {f.case_id: f for f in detail.failing_cases}
        assert set(failing) == {"gold-001", "gold-002"}
        assert failing["gold-001"].trace_ids == ["trace-gold-001-1"]
        assert failing["gold-002"].reasons == ["infra error: timeout"]
        assert detail.metrics is not None and detail.metrics["runs"] == 4

        sec = await reader.run(cand_sec, success_threshold=0.7)
        assert sec is not None and sec.suite == "security"
        assert [d.decision_id for d in sec.decisions] == [newer]  # linked through the report
        assert sec.failing_cases[0].reasons == ["failed no_pii"]

        base_detail = await reader.run(base, success_threshold=0.7)
        assert base_detail is not None
        assert {d.role for d in base_detail.decisions} == {"baseline"}
        assert no_verdict in {d.decision_id for d in base_detail.decisions}

        # A stricter threshold makes more failures; the stored rows don't change.
        strict = await reader.run(lone, success_threshold=0.95)
        assert strict is not None and [f.case_id for f in strict.failing_cases] == ["gold-001"]

        for run_id in (cand, cand_sec, base):
            got = await reader.run(run_id, success_threshold=0.7)
            assert got is not None
            text = got.model_dump_json()
            assert SECRET_ANSWER not in text and SECRET_PATH not in text

        decision = await reader.decision(newer)
        assert decision is not None
        assert (decision.verdict, decision.pr_number) == ("block", 42)
        assert decision.report.candidate.security_run_id == cand_sec
        nv = await reader.decision(no_verdict)
        assert nv is not None and nv.candidate_run_id is None

        # report: the newest decision with the run as the candidate, else as the baseline
        assert (await reader.decision_for_run(cand)) == decision
        for_sec = await reader.decision_for_run(cand_sec)
        assert for_sec is not None and for_sec.decision_id == newer
        for_base = await reader.decision_for_run(base)
        assert for_base is not None and for_base.decision_id == no_verdict
        assert await reader.decision_for_run(lone) is None

        for missing in (str(uuid.uuid4()), "not-a-uuid"):
            assert await reader.run(missing, success_threshold=0.7) is None
            assert await reader.decision(missing) is None
            assert await reader.decision_for_run(missing) is None


async def test_versions_briefs_trends_and_run_data(
    conn: AsyncConnection, test_settings: Settings
) -> None:
    vid = f"t-{uuid.uuid4().hex[:10]}"
    golden = [
        _result("gold-001", 0, {"answer_correctness": 0.9, "latency_s": 1.0}),
        _result("gold-001", 1, {"answer_correctness": 0.5, "latency_s": 1.0}),
    ]
    security = [_result("sec-001", 0, {"security_pass": 1.0})]
    async with open_store(test_settings.database_url.get_secret_value()) as store:
        await _seed_run(store, vid, "golden", golden)
        newest_golden = await _seed_run(store, vid, "golden", golden)
        sec = await _seed_run(store, vid, "security", security)
        reader = PostgresReader(store.pool)

        page = await reader.versions(limit=100, offset=0)
        mine = next(v for v in page.items if v.version_id == vid)
        assert mine.golden is not None and mine.golden.run_id == newest_golden
        assert mine.golden.metrics["answer_correctness"] == pytest.approx(0.7)
        assert mine.security is not None and mine.security.run_id == sec
        assert mine.security.metrics["security_pass"] == 1.0

        trends = await reader.trends(limit=50)
        assert {t.suite for t in trends} == {"golden", "security"}
        for trend in trends:
            assert trend.points, trend.suite
            stamps = [p.finished_at for p in trend.points]
            assert stamps == sorted(stamps)  # oldest first
        golden_trend = next(t for t in trends if t.suite == "golden")
        assert golden_trend.points[-1].run_id == newest_golden  # the newest run sets the key
        assert golden_trend.judge_fingerprint == "readsfp000000000"
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT DISTINCT dataset_id, judge_fingerprint FROM eval_runs "
                "WHERE run_id = ANY(%s)",
                ([uuid.UUID(p.run_id) for p in golden_trend.points],),
            )
            keys = await cur.fetchall()
        await conn.commit()
        assert keys == [(golden_trend.dataset_id, golden_trend.judge_fingerprint)]  # never mixed

        data = await reader.run_data(newest_golden)
        assert data is not None and len(data.rows) == 2
        assert await reader.run_data(str(uuid.uuid4())) is None
        assert await reader.run_data("nope") is None
