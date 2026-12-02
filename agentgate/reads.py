"""Read-only views of stored results, for the public API, the dashboard and `agentgate report`.

Every query is parameterized and names its columns. Nothing here returns trajectories, answers,
tool arguments, retrieved context or `datasets.path`: the public pages show scores, verdicts,
provenance and trace ids, never what the agent said. A failing case's `error` column holds an
error kind (`timeout`, `llm_error`, ...), never a message.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import datetime
from typing import Any, Literal, Protocol

from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel

from agentgate.reporters.json_report import GateReport

POOL_TIMEOUT_S = 5.0
MAX_PAGE = 100
MAX_FAILING_ROWS = 2000  # case-runs read per run (50 cases x K=10 fits four times over)
MAX_RUN_DECISIONS = 20
SECURITY_PREFIX = "security/"  # dataset names: golden/v1, security/v1

Suite = Literal["golden", "security"]


class VersionSummary(BaseModel):
    """One agent version, with its newest verdict as a gate candidate."""

    version_id: str
    model: str
    created_at: datetime
    runs: int
    last_run_at: datetime | None
    latest_decision_id: str | None  # newest decision with this version as the candidate
    latest_verdict: str | None  # None: never a candidate ("baseline only")
    latest_pr_number: int | None


class VersionPage(BaseModel):
    items: list[VersionSummary]
    total: int
    limit: int
    offset: int


class RunDecisionRef(BaseModel):
    decision_id: str
    verdict: str
    role: Literal["baseline", "candidate"]
    pr_number: int | None
    created_at: datetime


class FailingCase(BaseModel):
    """A case that failed in at least one repeat. `reasons` are scores and check names only."""

    case_id: str
    failed_repeats: int
    reasons: list[str]
    trace_ids: list[str]


class RunDetail(BaseModel):
    run_id: str
    suite: Suite
    status: str
    version_id: str
    model: str
    dataset_id: str
    dataset_name: str
    judge_model: str
    judge_version: str
    judge_fingerprint: str
    git_sha: str
    repeats: int
    case_count: int | None
    case_limit: int | None
    cost_usd: float
    judge_cost_usd: float
    metrics: dict[str, Any] | None  # RunMetrics as stored; None while the run is in progress
    started_at: datetime
    finished_at: datetime | None
    decisions: list[RunDecisionRef]
    failing_cases: list[FailingCase]


class DecisionDetail(BaseModel):
    decision_id: str
    verdict: str
    baseline_ref: str | None
    candidate_ref: str | None
    baseline_run_id: str | None
    candidate_run_id: str | None
    pr_number: int | None
    git_sha: str
    created_at: datetime
    reasons: list[str]
    report: GateReport


class Reader(Protocol):
    async def versions(self, *, limit: int, offset: int) -> VersionPage: ...

    async def run(self, run_id: str, *, success_threshold: float) -> RunDetail | None: ...

    async def decision(self, decision_id: str) -> DecisionDetail | None: ...

    async def decision_for_run(self, run_id: str) -> DecisionDetail | None: ...


_VERSIONS = """
SELECT v.version_id, v.model, v.created_at, count(r.run_id),
       max(COALESCE(r.finished_at, r.started_at)) AS last_run_at,
       d.decision_id, d.verdict, d.pr_number
FROM agent_versions v
LEFT JOIN eval_runs r USING (version_id)
LEFT JOIN LATERAL (
    SELECT gd.decision_id, gd.verdict, gd.pr_number
    FROM gate_decisions gd JOIN eval_runs cr ON cr.run_id = gd.candidate_run_id
    WHERE cr.version_id = v.version_id
    ORDER BY gd.created_at DESC
    LIMIT 1
) d ON true
GROUP BY v.version_id, v.model, v.created_at, d.decision_id, d.verdict, d.pr_number
ORDER BY last_run_at DESC NULLS LAST, v.version_id
LIMIT %s OFFSET %s
"""
_VERSION_COUNT = "SELECT count(*) FROM agent_versions"
_RUN = """
SELECT r.run_id, r.status, r.version_id, v.model, r.dataset_id, d.name, r.judge_model,
       r.judge_version, r.judge_fingerprint, r.git_sha, r.repeats, r.case_count, r.case_limit,
       r.cost_usd, r.judge_cost_usd, r.metrics_json, r.started_at, r.finished_at
FROM eval_runs r
JOIN agent_versions v USING (version_id)
JOIN datasets d USING (dataset_id)
WHERE r.run_id = %s
"""
# A security run is linked to a decision through the stored report, not a column.
_RUN_DECISIONS = """
SELECT decision_id, verdict, pr_number, created_at,
       COALESCE(candidate_run_id = %(id)s
                OR report_json -> 'candidate' ->> 'security_run_id' = %(text_id)s,
                false) AS is_candidate
FROM gate_decisions
WHERE candidate_run_id = %(id)s OR baseline_run_id = %(id)s
   OR report_json -> 'candidate' ->> 'security_run_id' = %(text_id)s
   OR report_json -> 'baseline' ->> 'security_run_id' = %(text_id)s
ORDER BY created_at DESC
LIMIT %(limit)s
"""
_FAILING = """
SELECT case_id, metrics_json, trace_id, infra_error, error
FROM case_results
WHERE run_id = %s
  AND (infra_error OR error IS NOT NULL
       OR (metrics_json ->> 'security_pass')::float < 1
       OR (metrics_json ->> 'answer_correctness')::float < %s)
ORDER BY case_id, repeat_idx
LIMIT %s
"""
_DECISION_COLUMNS = """
SELECT decision_id, verdict, baseline_ref, candidate_ref, baseline_run_id, candidate_run_id,
       pr_number, git_sha, created_at, reasons, report_json
FROM gate_decisions
"""
_DECISION = _DECISION_COLUMNS + "WHERE decision_id = %s"
# The newest decision that judged this run as the candidate, else as the baseline.
_DECISION_FOR_RUN = (
    _DECISION_COLUMNS
    + """
WHERE candidate_run_id = %(id)s OR baseline_run_id = %(id)s
   OR report_json -> 'candidate' ->> 'security_run_id' = %(text_id)s
   OR report_json -> 'baseline' ->> 'security_run_id' = %(text_id)s
-- COALESCE: a no-verdict decision may have no candidate run, and NULL must not sort apart.
ORDER BY COALESCE(candidate_run_id = %(id)s
                  OR report_json -> 'candidate' ->> 'security_run_id' = %(text_id)s,
                  false) DESC,
         created_at DESC
LIMIT 1
"""
)


def parse_uuid(value: str) -> str | None:
    """The canonical form of a uuid, or None when `value` is not one."""
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def suite_of(dataset_name: str) -> Suite:
    return "security" if dataset_name.startswith(SECURITY_PREFIX) else "golden"


def failure_reasons(
    metrics: dict[str, Any], *, infra_error: bool, error: str | None, success_threshold: float
) -> list[str]:
    """Why one case-run failed, from its scores alone (no answer text)."""
    reasons: list[str] = []
    if infra_error:
        reasons.append(f"infra error: {error or 'unknown'}")
    elif error is not None:
        reasons.append(f"agent error: {error}")
    score = metrics.get("answer_correctness")
    if isinstance(score, int | float) and score < success_threshold:
        reasons.append(f"answer_correctness {score:.2f} < {success_threshold:.2f}")
    passed = metrics.get("security_pass")
    if isinstance(passed, int | float) and passed < 1:
        failed = sorted(
            k.removeprefix("check_")
            for k, v in metrics.items()
            if k.startswith("check_") and isinstance(v, int | float) and v < 1
        )
        reasons.append("failed " + ", ".join(failed) if failed else "security check failed")
    return reasons


def group_failing(rows: list[tuple[Any, ...]], *, success_threshold: float) -> list[FailingCase]:
    """Group failing case-runs (case_id, metrics, trace_id, infra_error, error) by case."""
    reasons: dict[str, list[str]] = defaultdict(list)
    traces: dict[str, list[str]] = defaultdict(list)
    counts: dict[str, int] = defaultdict(int)
    for case_id, metrics, trace_id, infra_error, error in rows:
        why = failure_reasons(
            metrics or {}, infra_error=infra_error, error=error, success_threshold=success_threshold
        )
        if not why:
            continue
        counts[case_id] += 1
        reasons[case_id].extend(r for r in why if r not in reasons[case_id])
        if trace_id:
            traces[case_id].append(str(trace_id))
    return [
        FailingCase(
            case_id=cid, failed_repeats=counts[cid], reasons=reasons[cid], trace_ids=traces[cid]
        )
        for cid in sorted(counts)
    ]


class PostgresReader:
    """Reads through the given pool. A read-only database role is enough (docs/deploy.md)."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self.pool = pool

    async def versions(self, *, limit: int, offset: int) -> VersionPage:
        limit = max(1, min(limit, MAX_PAGE))
        offset = max(0, offset)
        async with self.pool.connection(timeout=POOL_TIMEOUT_S) as conn:
            cur = await conn.execute(_VERSIONS, (limit, offset))
            rows = await cur.fetchall()
            cur = await conn.execute(_VERSION_COUNT)
            total_row = await cur.fetchone()
        items = [
            VersionSummary(
                version_id=r[0],
                model=r[1],
                created_at=r[2],
                runs=r[3],
                last_run_at=r[4],
                latest_decision_id=str(r[5]) if r[5] is not None else None,
                latest_verdict=r[6],
                latest_pr_number=r[7],
            )
            for r in rows
        ]
        total = int(total_row[0]) if total_row else 0
        return VersionPage(items=items, total=total, limit=limit, offset=offset)

    async def run(self, run_id: str, *, success_threshold: float) -> RunDetail | None:
        rid = parse_uuid(run_id)
        if rid is None:
            return None
        async with self.pool.connection(timeout=POOL_TIMEOUT_S) as conn:
            cur = await conn.execute(_RUN, (rid,))
            head = await cur.fetchone()
            if head is None:
                return None
            params = {"id": rid, "text_id": rid, "limit": MAX_RUN_DECISIONS}
            cur = await conn.execute(_RUN_DECISIONS, params)
            decisions = await cur.fetchall()
            cur = await conn.execute(_FAILING, (rid, success_threshold, MAX_FAILING_ROWS))
            failing = await cur.fetchall()
        return RunDetail(
            run_id=str(head[0]),
            status=head[1],
            version_id=head[2],
            model=head[3],
            dataset_id=head[4],
            dataset_name=head[5],
            suite=suite_of(head[5]),
            judge_model=head[6],
            judge_version=head[7],
            judge_fingerprint=head[8],
            git_sha=head[9],
            repeats=head[10],
            case_count=head[11],
            case_limit=head[12],
            cost_usd=float(head[13]),
            judge_cost_usd=float(head[14]),
            metrics=head[15],
            started_at=head[16],
            finished_at=head[17],
            decisions=[
                RunDecisionRef(
                    decision_id=str(d[0]),
                    verdict=d[1],
                    pr_number=d[2],
                    created_at=d[3],
                    role="candidate" if d[4] else "baseline",
                )
                for d in decisions
            ],
            failing_cases=group_failing(list(failing), success_threshold=success_threshold),
        )

    async def decision(self, decision_id: str) -> DecisionDetail | None:
        did = parse_uuid(decision_id)
        if did is None:
            return None
        async with self.pool.connection(timeout=POOL_TIMEOUT_S) as conn:
            cur = await conn.execute(_DECISION, (did,))
            row = await cur.fetchone()
        return _decision(row) if row is not None else None

    async def decision_for_run(self, run_id: str) -> DecisionDetail | None:
        rid = parse_uuid(run_id)
        if rid is None:
            return None
        async with self.pool.connection(timeout=POOL_TIMEOUT_S) as conn:
            cur = await conn.execute(_DECISION_FOR_RUN, {"id": rid, "text_id": rid})
            row = await cur.fetchone()
        return _decision(row) if row is not None else None


def _decision(row: tuple[Any, ...]) -> DecisionDetail:
    return DecisionDetail(
        decision_id=str(row[0]),
        verdict=row[1],
        baseline_ref=row[2],
        candidate_ref=row[3],
        baseline_run_id=str(row[4]) if row[4] is not None else None,
        candidate_run_id=str(row[5]) if row[5] is not None else None,
        pr_number=row[6],
        git_sha=row[7],
        created_at=row[8],
        reasons=list(row[9] or []),
        report=GateReport.model_validate(row[10]),
    )
