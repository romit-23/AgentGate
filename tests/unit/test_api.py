"""Public read API (PRD 11): routes, validation, error handling, nothing private in responses."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import psycopg
import pytest

from agentgate.config import StatsSection
from agentgate.gate.policy import GateVerdict
from agentgate.reads import (
    DecisionDetail,
    FailingCase,
    RunDecisionRef,
    RunDetail,
    VersionPage,
    VersionSummary,
)
from agentgate.reporters.json_report import GateReport, SideInfo
from app.main import create_app

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
RUN_ID = "0f93ed7b-6d44-483d-92aa-9b7732d43d57"
DECISION_ID = "e7fc1387-fafe-4d51-b266-5489262c4577"
# Words that would mean an answer, a trajectory or a file path got into a public response.
PRIVATE_KEYS = ("trajectory", "final_answer", "retrieved_context", "tool_calls", "path", "args")


def gate_report(decision_id: str = DECISION_ID) -> GateReport:
    return GateReport(
        decision_id=decision_id,
        verdict=GateVerdict(verdict="pass", metrics=[], hard_rules=[], flipped=[], suggestions=[]),
        baseline=SideInfo(ref="main", run_id=RUN_ID, cached=True),
        candidate=SideInfo(ref="<script>alert(1)</script>"),
        stats=StatsSection(),
        created_at=NOW.isoformat(),
    )


def run_detail(**overrides: Any) -> RunDetail:
    fields: dict[str, Any] = {
        "run_id": RUN_ID,
        "suite": "golden",
        "status": "completed",
        "version_id": "bb3de7a4ed3e29e6",
        "model": "openai/gpt-5.4-mini",
        "dataset_id": "849908c4" * 8,
        "dataset_name": "golden/v1",
        "judge_model": "openai/gpt-5.2",
        "judge_version": "judge-v1",
        "judge_fingerprint": "6df7258fc3ff0000",
        "git_sha": "c" * 40,
        "repeats": 3,
        "case_count": 50,
        "case_limit": None,
        "cost_usd": 0.28,
        "judge_cost_usd": 1.69,
        "metrics": {"answer_correctness": {"value": 0.93, "n": 150}},
        "started_at": NOW,
        "finished_at": NOW,
        "decisions": [
            RunDecisionRef(
                decision_id=DECISION_ID,
                verdict="pass",
                role="baseline",
                pr_number=7,
                created_at=NOW,
            )
        ],
        "failing_cases": [
            FailingCase(
                case_id="gold-038",
                failed_repeats=1,
                reasons=["answer_correctness 0.40 < 0.70"],
                trace_ids=["2a652103"],
            )
        ],
    }
    fields.update(overrides)
    return RunDetail.model_validate(fields)


class FakeReader:
    def __init__(self, fail: BaseException | None = None) -> None:
        self.fail = fail
        self.calls: list[tuple[str, Any]] = []

    def _check(self) -> None:
        if self.fail is not None:
            raise self.fail

    async def versions(self, *, limit: int, offset: int) -> VersionPage:
        self.calls.append(("versions", (limit, offset)))
        self._check()
        item = VersionSummary(
            version_id="bb3de7a4ed3e29e6",
            model="openai/gpt-5.4-mini",
            created_at=NOW,
            runs=9,
            last_run_at=NOW,
            latest_decision_id=None,
            latest_verdict=None,
            latest_pr_number=None,
        )
        return VersionPage(items=[item], total=1, limit=limit, offset=offset)

    async def run(self, run_id: str, *, success_threshold: float) -> RunDetail | None:
        self.calls.append(("run", (run_id, success_threshold)))
        self._check()
        return run_detail() if run_id == RUN_ID else None

    async def decision(self, decision_id: str) -> DecisionDetail | None:
        self.calls.append(("decision", decision_id))
        self._check()
        if decision_id != DECISION_ID:
            return None
        return DecisionDetail(
            decision_id=DECISION_ID,
            verdict="pass",
            baseline_ref="main",
            candidate_ref="<script>alert(1)</script>",
            baseline_run_id=RUN_ID,
            candidate_run_id=None,
            pr_number=7,
            git_sha="f" * 40,
            created_at=NOW,
            reasons=[],
            report=gate_report(),
        )

    async def decision_for_run(self, run_id: str) -> DecisionDetail | None:
        return None


async def _get(path: str, reader: FakeReader | None, **state: Any) -> httpx.Response:
    app = create_app(run_lifespan=False)
    if reader is not None:
        app.state.reader = reader
    for key, value in state.items():
        setattr(app.state, key, value)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path)


def _keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


async def test_versions_page() -> None:
    reader = FakeReader()
    resp = await _get("/api/versions?limit=5&offset=10", reader)
    assert resp.status_code == 200
    body = resp.json()
    assert (body["total"], body["limit"], body["offset"]) == (1, 5, 10)
    assert body["items"][0]["latest_verdict"] is None
    assert reader.calls == [("versions", (5, 10))]


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "offset=-1", "limit=x"])
async def test_versions_rejects_bad_paging(query: str) -> None:
    reader = FakeReader()
    resp = await _get(f"/api/versions?{query}", reader)
    assert resp.status_code == 422
    assert reader.calls == []


async def test_run_found_uses_the_configured_threshold() -> None:
    reader = FakeReader()
    resp = await _get(f"/api/runs/{RUN_ID}", reader, success_threshold=0.8)
    assert resp.status_code == 200
    body = resp.json()
    assert body["run_id"] == RUN_ID
    assert body["failing_cases"][0]["trace_ids"] == ["2a652103"]
    assert reader.calls == [("run", (RUN_ID, 0.8))]


async def test_run_uppercase_uuid_is_canonicalized() -> None:
    reader = FakeReader()
    resp = await _get(f"/api/runs/{RUN_ID.upper()}", reader)
    assert resp.status_code == 200
    assert reader.calls == [("run", (RUN_ID, 0.7))]  # the default threshold


@pytest.mark.parametrize("path", ["/api/runs/0f93ed7b", "/api/decisions/1;DROP TABLE x"])
async def test_invalid_ids_are_422_without_a_query(path: str) -> None:
    reader = FakeReader()
    resp = await _get(path, reader)
    assert resp.status_code == 422
    assert reader.calls == []


@pytest.mark.parametrize("kind", ["runs", "decisions"])
async def test_unknown_ids_are_404(kind: str) -> None:
    resp = await _get(f"/api/{kind}/{uuid.uuid4()}", FakeReader())
    assert resp.status_code == 404


async def test_decision_found() -> None:
    resp = await _get(f"/api/decisions/{DECISION_ID}", FakeReader())
    assert resp.status_code == 200
    body = resp.json()
    assert body["report"]["decision_id"] == DECISION_ID
    assert body["candidate_ref"] == "<script>alert(1)</script>"  # JSON, not HTML: kept as data
    assert resp.headers["content-type"].startswith("application/json")


async def test_responses_carry_no_private_fields() -> None:
    reader = FakeReader()
    for path in ("/api/versions", f"/api/runs/{RUN_ID}", f"/api/decisions/{DECISION_ID}"):
        resp = await _get(path, reader)
        assert resp.status_code == 200
        leaked = {k for k in _keys(resp.json()) if any(p in k for p in PRIVATE_KEYS)}
        assert leaked == set(), path


@pytest.mark.parametrize(
    "error",
    [
        psycopg.OperationalError("connection to host db.secret.example failed for user admin"),
        TimeoutError("pool timeout"),
    ],
)
async def test_database_errors_are_503_without_details(error: BaseException) -> None:
    for path in ("/api/versions", f"/api/runs/{RUN_ID}", f"/api/decisions/{DECISION_ID}"):
        resp = await _get(path, FakeReader(fail=error))
        assert resp.status_code == 503
        assert resp.json() == {"detail": "database unavailable"}
        assert "secret" not in resp.text


async def test_no_reader_is_503() -> None:
    resp = await _get("/api/versions", None)
    assert resp.status_code == 503


async def test_openapi_lists_the_read_endpoints() -> None:
    resp = await _get("/openapi.json", None)
    paths = resp.json()["paths"]
    assert {"/api/versions", "/api/runs/{run_id}", "/api/decisions/{decision_id}"} <= set(paths)
    assert set(paths["/api/runs/{run_id}"]) == {"get"}  # read-only
