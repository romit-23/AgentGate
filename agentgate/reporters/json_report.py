"""The gate's report of record: everything a verdict is traceable to, as one JSON document.

The markdown PR comment (reporters/markdown.py) is rendered from this model, and
`gate_decisions.report_json` stores it, so a decision can be re-rendered later.
"""

from __future__ import annotations

from pydantic import BaseModel

from agentgate.config import StatsSection
from agentgate.gate.policy import GateVerdict, SecurityOutcome


class SideInfo(BaseModel):
    """One side of the comparison (baseline or candidate)."""

    ref: str | None = None  # what the user typed
    git_sha: str | None = None
    version_id: str | None = None
    model: str | None = None
    run_id: str | None = None
    cached: bool = False
    cost_usd: float = 0.0  # agent + judge spend of THIS gate run (0 when cached)
    estimate_usd: float | None = None


class GateReport(BaseModel):
    decision_id: str
    verdict: GateVerdict
    baseline: SideInfo
    candidate: SideInfo
    cases: int | None = None
    repeats: int | None = None
    dataset_id: str | None = None
    judge_fingerprint: str | None = None
    stats: StatsSection
    security: SecurityOutcome | None = None
    created_at: str  # ISO 8601, UTC


def render_json(report: GateReport) -> str:
    return report.model_dump_json(indent=2)
