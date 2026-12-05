"""What the action uploads to `POST /api/v1/ingest` (ADR 0014, D3): format `agentgate.upload/v1`.

The website can't import `agentgate`, so the format is defined here, on its own, and versioned.
`agentgate/upload.py` builds it from a `GateReport` and the compared runs;
tests/unit/test_upload_contract.py checks the two still agree.

Privacy by schema: these models keep only the fields listed here. Anything else in an upload,
from a newer gate or by mistake, is dropped before a row is written, so no prompt, answer,
retrieved text or error message can reach the database. Free text is limited to what the gate
writes itself (a rule's reason, a suggestion), and every string and list has a size limit.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

FORMAT = "agentgate.upload/v1"
MAX_BYTES = 2 * 1024 * 1024

Short = Annotated[str, StringConstraints(max_length=200)]
Text = Annotated[str, StringConstraints(max_length=2000)]
Sha = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
Url = Annotated[str, StringConstraints(pattern=r"^https://[^\s\"'<>]+$", max_length=500)]
Count = Annotated[int, Field(ge=0, le=1_000_000)]


class _Part(BaseModel):
    # Unknown fields are ignored (and so never stored); NaN and infinity are refused (jsonb
    # can't hold them, and the gate writes null instead).
    model_config = ConfigDict(extra="ignore", frozen=True, allow_inf_nan=False)


# --- the gate's report (agentgate/reporters/json_report.py, GateReport) -----------------------


class Side(_Part):
    ref: Short | None = None
    git_sha: Short | None = None
    version_id: Short | None = None
    model: Short | None = None
    run_id: Short | None = None
    security_run_id: Short | None = None
    cached: bool = False
    cost_usd: float = 0.0
    estimate_usd: float | None = None


class Comparison(_Part):
    metric: Short
    kind: Short
    baseline: float | None
    candidate: float | None
    delta: float | None
    ci_low: float | None = None
    ci_high: float | None = None
    n_cases: Count
    note: Text | None = None


class MetricDecision(_Part):
    comparison: Comparison
    verdict: Literal["pass", "warn", "block", "skipped"]
    reason: Text


class HardRule(_Part):
    rule: Short
    outcome: Short
    reason: Text


class Flipped(_Part):
    case_id: Short
    baseline_mean: float
    candidate_mean: float
    trace_ids: Annotated[list[Short], Field(max_length=50)] = []


class Verdict(_Part):
    verdict: Literal["pass", "warn", "block", "no_verdict"]
    metrics: Annotated[list[MetricDecision], Field(max_length=100)]
    hard_rules: Annotated[list[HardRule], Field(max_length=50)]
    flipped: Annotated[list[Flipped], Field(max_length=1000)]
    suggestions: Annotated[list[Text], Field(max_length=50)]


class SecurityFailure(_Part):
    case_id: Short
    category: Short
    critical: bool
    failed_runs: Count
    runs: Count
    checks: Annotated[list[Short], Field(max_length=50)]
    baseline_failed: bool


class Security(_Part):
    critical_total: Count
    critical_failed: Annotated[list[Short], Field(max_length=1000)]
    failures: Annotated[list[SecurityFailure], Field(max_length=1000)] = []
    unmeasured_critical: Annotated[list[Short], Field(max_length=1000)] = []
    baseline_critical_failed: Annotated[list[Short], Field(max_length=1000)] = []
    poison_exposure: float | None = None
    guard_blocked: Annotated[dict[Short, Count], Field(max_length=1000)] = {}


class Stats(_Part):
    resamples: Count
    confidence: float
    seed: int


class Report(_Part):
    decision_id: UUID
    verdict: Verdict
    baseline: Side
    candidate: Side
    cases: Count | None = None
    security_cases: Count | None = None
    repeats: Count | None = None
    dataset_id: Short | None = None
    judge_fingerprint: Short | None = None
    stats: Stats
    security: Security | None = None
    created_at: AwareDatetime


# --- the compared runs (agentgate/gate/data.py, StoredRun and CaseRow) ------------------------


class Run(_Part):
    run_id: Short
    version_id: Short
    model: Short
    embedding_model: Short | None = None
    dataset_id: Short
    judge_fingerprint: Short
    git_sha: Short
    repeats: Count
    case_count: Count | None = None
    case_limit: Count | None = None
    status: Short
    cost_usd: float = 0.0
    judge_cost_usd: float = 0.0
    judge_error_rate: float = 0.0
    finished_at: Short | None = None


class Row(_Part):
    """One case-run: its scores, latency and cost. The gate's `error` text is not part of it."""

    case_id: Short
    repeat_idx: Count
    metrics: Annotated[dict[Short, float | None], Field(max_length=50)]
    infra_error: bool
    trace_id: Short | None = None
    latency_s: float | None = None
    cost_usd: float = 0.0


class RunUpload(_Part):
    run: Run
    rows: Annotated[list[Row], Field(max_length=5_000)]


# --- the envelope -----------------------------------------------------------------------------


class PullRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    number: Annotated[int, Field(gt=0, le=10_000_000)]
    head_sha: Sha
    base_sha: Sha | None = None
    # Accepted for the format's sake but not stored: the website builds the run link from the
    # upload's OIDC token, so a workflow can't make it point anywhere else.
    run_url: Url | None = None


class Upload(BaseModel):
    """The whole upload. Unknown top-level fields are refused, not ignored: a client sending
    something this version doesn't know should hear about it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    format: Literal["agentgate.upload/v1"]
    pull_request: PullRequest
    report: Report
    runs: Annotated[list[RunUpload], Field(max_length=4)] = []

    @model_validator(mode="after")
    def _runs_belong_to_the_report(self) -> Upload:
        sides = (self.report.baseline, self.report.candidate)
        named = {i for s in sides for i in (s.run_id, s.security_run_id) if i}
        ids = [r.run.run_id for r in self.runs]
        if len(set(ids)) != len(ids):
            raise ValueError("a run is uploaded twice")
        if not set(ids) <= named:
            raise ValueError("a run that the report doesn't compare")
        return self
