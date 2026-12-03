"""Dashboard pages (PRD 7.10): rendering, escaping, empty states, headers, view helpers."""

from __future__ import annotations

import re
from typing import Any

import httpx
import psycopg
import pytest
from pydantic import ValidationError

from agentgate.gate.data import CaseRow, RunData, StoredRun
from agentgate.gate.policy import GateVerdict
from agentgate.reads import (
    DecisionDetail,
    RunBrief,
    RunDetail,
    Trend,
    TrendPoint,
    VersionPage,
    VersionSummary,
)
from app import views
from app.headers import CSP
from app.main import create_app
from app.settings import AppSettings
from tests.unit.test_api import DECISION_ID, NOW, RUN_ID, FakeReader, gate_report, run_detail

HOSTILE = '<script>alert("x")</script>'
EXTERNAL = re.compile(r"""(?:src|href)=["']?(?:https?:)?//""", re.IGNORECASE)


def _brief(**metrics: float | None) -> RunBrief:
    return RunBrief(
        run_id=RUN_ID,
        finished_at=NOW,
        dataset_id="d" * 64,
        dataset_name="golden/v1",
        judge_fingerprint="f" * 16,
        git_sha="c" * 40,
        metrics=metrics,
    )


class DashReader(FakeReader):
    def __init__(self, *, empty: bool = False, **kw: Any) -> None:
        super().__init__(**kw)
        self.empty = empty
        self.decision_row: DecisionDetail | None = None
        self.detail = run_detail()

    async def versions(self, *, limit: int, offset: int) -> VersionPage:
        self.calls.append(("versions", (limit, offset)))
        self._check()
        if self.empty:
            return VersionPage(items=[], total=0, limit=limit, offset=offset)
        items = [
            VersionSummary(
                version_id="bb3de7a4ed3e29e6",
                model=HOSTILE,
                created_at=NOW,
                runs=3,
                last_run_at=NOW,
                latest_decision_id=DECISION_ID,
                latest_verdict="block",
                latest_pr_number=7,
                latest_candidate_run_id=RUN_ID,
                golden=_brief(answer_correctness=0.91, latency_p95_s=7.4),
            ),
            VersionSummary(
                version_id="2a68835ea318",
                model="gemini/gemini-3.5-flash-lite",
                created_at=NOW,
                runs=1,
                last_run_at=None,
                latest_decision_id=None,
                latest_verdict=None,
                latest_pr_number=None,
            ),
        ]
        return VersionPage(items=items, total=45, limit=limit, offset=offset)

    async def trends(self, *, limit: int = 30) -> list[Trend]:
        self._check()
        if self.empty:
            return []
        points = [
            TrendPoint(
                run_id=RUN_ID, finished_at=NOW, version_id="v", metrics={"answer_correctness": v}
            )
            for v in (0.9, None, 0.93, 0.88)
        ]
        trend = Trend(
            suite="golden",
            dataset_id="d" * 64,
            dataset_name="golden/v1",
            judge_fingerprint="f" * 16,
            points=points,
        )
        return [trend]

    async def run(self, run_id: str, *, success_threshold: float) -> RunDetail | None:
        self.calls.append(("run", (run_id, success_threshold)))
        self._check()
        return self.detail if run_id == RUN_ID else None

    async def decision_for_run(self, run_id: str) -> DecisionDetail | None:
        return self.decision_row

    async def run_data(self, run_id: str) -> RunData | None:
        rows = [
            CaseRow(
                case_id=f"gold-{i:03d}",
                repeat_idx=r,
                metrics={"answer_correctness": s},
                infra_error=False,
                latency_s=2.0 + i,
                cost_usd=0.002,
            )
            for i, s in enumerate((1.0, 0.8, 0.4))
            for r in range(2)
        ]
        stored = StoredRun(
            run_id=RUN_ID,
            version_id="v",
            model="m",
            dataset_id="d",
            judge_fingerprint="f",
            git_sha="c",
            repeats=2,
            status="completed",
        )
        return RunData(run=stored, rows=rows)


async def _get(path: str, reader: Any, settings: AppSettings | None = None) -> httpx.Response:
    app = create_app(run_lifespan=False)
    if reader is not None:
        app.state.reader = reader
    if settings is not None:
        app.state.app_settings = settings
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path)


def _no_external(html: str) -> None:
    assert not EXTERNAL.search(html), EXTERNAL.findall(html)
    assert "<script>" not in html.replace('<script src="/static/vendor/', "")


async def test_index_renders_history_trends_and_escapes() -> None:
    resp = await _get("/", DashReader())
    assert resp.status_code == 200
    html = resp.text
    assert HOSTILE not in html and "&lt;script&gt;" in html
    assert "blocked" in html and "baseline only" in html and "PR #7" in html
    assert f'href="/runs/{RUN_ID}"' in html
    assert "<polyline points=" in html
    assert "1–20 of 45" in html and 'hx-get="/partials/history?offset=20"' in html
    _no_external(html)


async def test_index_empty_database() -> None:
    resp = await _get("/", DashReader(empty=True))
    assert resp.status_code == 200
    assert "No agent version has been scored yet" in resp.text
    assert "Trends" not in resp.text


async def test_history_partial_is_a_fragment() -> None:
    resp = await _get("/partials/history?offset=20", DashReader())
    assert resp.status_code == 200
    assert resp.text.lstrip().startswith('<section id="history"')
    assert "<html" not in resp.text
    assert "← Newer" in resp.text and "21–40 of 45" in resp.text


async def test_run_page_with_intervals_and_failures() -> None:
    reader = DashReader()
    resp = await _get(f"/runs/{RUN_ID}", reader)
    assert resp.status_code == 200
    html = resp.text
    assert "95% CI" in html and "latency p95" in html
    assert "gold-038" in html and "2a652103" in html
    assert "Gate decision" not in html  # this run only served as a baseline
    assert "Trace ids are Langfuse trace ids" in html  # no project id: no links
    _no_external(html)


async def test_run_page_shows_the_decision_it_was_judged_in() -> None:
    reader = DashReader()
    report = gate_report()
    report.candidate.run_id = RUN_ID
    reader.decision_row = DecisionDetail(
        decision_id=DECISION_ID,
        verdict="no_verdict",
        baseline_ref=HOSTILE,
        candidate_ref="pr",
        baseline_run_id=None,
        candidate_run_id=RUN_ID,
        pr_number=None,
        git_sha="f" * 40,
        created_at=NOW,
        reasons=[f"reason {HOSTILE}"],
        report=report.model_copy(
            update={
                "verdict": GateVerdict(
                    verdict="no_verdict", metrics=[], hard_rules=[], flipped=[], suggestions=[]
                )
            }
        ),
    )
    resp = await _get(f"/runs/{RUN_ID}", reader)
    assert resp.status_code == 200
    assert "Gate decision" in resp.text and "no verdict" in resp.text
    assert HOSTILE not in resp.text


async def test_run_page_trace_links_need_a_project_id() -> None:
    settings = AppSettings(_env_file=None, langfuse_project_id="proj_1")
    resp = await _get(f"/runs/{RUN_ID}", DashReader(), settings)
    assert 'href="https://cloud.langfuse.com/project/proj_1/traces/2a652103"' in resp.text
    assert 'rel="noopener noreferrer"' in resp.text


@pytest.mark.parametrize("path", ["/runs/nope", "/runs/00000000-0000-0000-0000-000000000000"])
async def test_run_page_not_found(path: str) -> None:
    resp = await _get(path, DashReader())
    assert resp.status_code == 404
    assert "Run not found" in resp.text


@pytest.mark.parametrize("path", ["/", "/partials/history", f"/runs/{RUN_ID}"])
async def test_database_down_is_503_without_details(path: str) -> None:
    error = psycopg.OperationalError("host db.secret.example user admin")
    resp = await _get(path, DashReader(fail=error))
    assert resp.status_code == 503
    assert "secret" not in resp.text


async def test_no_reader_is_503() -> None:
    assert (await _get("/", None)).status_code == 503


async def test_security_headers_and_docs_exception() -> None:
    page = await _get("/", DashReader())
    assert page.headers["content-security-policy"] == CSP
    assert page.headers["x-content-type-options"] == "nosniff"
    assert page.headers["x-frame-options"] == "DENY"
    api = await _get("/api/versions", DashReader())
    assert api.headers["content-security-policy"] == CSP
    docs = await _get("/docs", None)
    assert "cdn.jsdelivr.net" in docs.headers["content-security-policy"]
    assert (await _get("/redoc", None)).status_code == 404


async def test_static_files_are_served() -> None:
    css = await _get("/static/style.css", None)
    assert css.status_code == 200 and "text/css" in css.headers["content-type"]
    js = await _get("/static/vendor/htmx-2.0.11.min.js", None)
    assert js.status_code == 200


async def test_pages_stay_out_of_openapi() -> None:
    paths = (await _get("/openapi.json", None)).json()["paths"]
    assert "/" not in paths and "/runs/{run_id}" not in paths


# --- views and settings --------------------------------------------------------------------------


def test_fmt() -> None:
    assert views.fmt("latency_p95_s", 7.36) == "7.4 s"
    assert views.fmt("cost_per_success", 0.00271) == "$0.0027"
    assert views.fmt("answer_correctness", 0.9) == "0.90"
    assert views.fmt("groundedness", None) == "—"
    assert views.interval("answer_correctness", None, 0.9) == "—"
    assert views.verdict_label(None) == "baseline only"


def test_sparkline_skips_missing_values() -> None:
    assert views.sparkline([0.5]) is None
    assert views.sparkline([None, 0.5, None]) is None
    line = views.sparkline([0.8, None, 0.9])
    assert line is not None
    assert line.count == 2 and (line.low, line.high) == (0.8, 0.9)
    assert line.points == "2.0,26.0 118.0,2.0"  # first and last x, low at the bottom
    flat = views.sparkline([0.5, 0.5])
    assert flat is not None and flat.points == "2.0,14.0 118.0,14.0"


def test_trace_url_validation() -> None:
    s = AppSettings(_env_file=None, langfuse_project_id="p1")
    assert s.trace_url("abc123") == "https://cloud.langfuse.com/project/p1/traces/abc123"
    assert s.trace_url("../../evil") is None
    assert s.trace_url(None) is None
    assert AppSettings(_env_file=None).trace_url("abc") is None


@pytest.mark.parametrize(
    "fields",
    [
        {"langfuse_host": "http://langfuse.example"},
        {"langfuse_host": "javascript:alert(1)"},
        {"langfuse_project_id": "a/b"},
    ],
)
def test_settings_reject_unsafe_values(fields: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        AppSettings.model_validate(fields)
