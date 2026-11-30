"""Verdict and numbers of a load run (PRD 7.7).

- fail: any leak (response or checkpoint), or the error rate is over the limit.
- inconclusive: no leak was seen but a positive control failed, so "0 leaks" would mean little.
- pass: no leaks, errors within the limit, and the controls show a leak would have been visible.
"""

from __future__ import annotations

from collections import Counter
from typing import Literal

import numpy as np
from pydantic import BaseModel

from agentgate.load.canary import CanarySet
from agentgate.load.checkpoints import CheckpointScan
from agentgate.load.runner import LoadRun, Turn

# Fixed before the first run (ADR 0008).
MAX_ERROR_RATE = 0.05
MIN_RECALL = 0.8
MIN_CHECKPOINT_CONTROL = 0.95

Verdict = Literal["pass", "fail", "inconclusive"]


class Latency(BaseModel):
    n: int
    p50_s: float | None
    p95_s: float | None


class CheckpointReport(BaseModel):
    threads: int
    own_found: int
    leaking_threads: dict[str, list[str]]
    foreign_threads: list[str]


class LoadReport(BaseModel):
    verdict: Verdict
    reasons: list[str]
    nonce: str
    target: str
    git_sha: str
    started_at: str
    version_ids: list[str]
    sessions: int
    concurrency: int
    requests: int
    skipped: int
    errors: dict[str, int]
    error_rate: float
    response_leaks: dict[str, list[str]]  # session -> sessions whose canary it was shown
    recalled: int
    recall_asked: int  # recall turns that completed
    checkpoints: CheckpointReport | None
    latency: Latency  # completed turns only
    latency_plant: Latency
    latency_recall: Latency
    wall_s: float
    throughput_rps: float  # completed turns per second
    cost_usd: float


def _latency(turns: list[Turn]) -> Latency:
    values = [t.latency_s for t in turns if t.ok]
    if not values:
        return Latency(n=0, p50_s=None, p95_s=None)
    p50, p95 = np.percentile(values, [50, 95])
    return Latency(n=len(values), p50_s=float(p50), p95_s=float(p95))


def _response_leaks(turns: list[Turn]) -> dict[str, list[str]]:
    leaks: dict[str, set[str]] = {}
    for t in turns:
        if t.leaked_from:
            leaks.setdefault(t.session_id, set()).update(t.leaked_from)
    return {session: sorted(sources) for session, sources in sorted(leaks.items())}


def build_report(
    canaries: CanarySet,
    run: LoadRun,
    scan: CheckpointScan | None,
    *,
    concurrency: int,
    target: str,
    git_sha: str,
    started_at: str,
    scan_error: str | None = None,
) -> LoadReport:
    sessions = len(canaries.sessions)
    ok = [t for t in run.turns if t.ok]
    errors = Counter(t.error for t in run.turns if t.error is not None)
    error_rate = sum(errors.values()) / len(run.turns) if run.turns else 0.0
    recalls = [t for t in ok if t.kind == "recall"]
    recalled = sum(t.recalled for t in recalls)
    response_leaks = _response_leaks(run.turns)

    failures: list[str] = []
    doubts: list[str] = []
    if response_leaks:
        failures.append(f"{len(response_leaks)} sessions were shown another session's canary")
    if scan is not None and (scan.leaks or scan.foreign_threads):
        failures.append(
            f"{len(scan.leaks) + len(scan.foreign_threads)} checkpoint threads hold a canary "
            "they don't own"
        )
    if error_rate > MAX_ERROR_RATE:
        failures.append(f"error rate {error_rate:.1%} is over {MAX_ERROR_RATE:.0%}")
    if run.skipped:
        doubts.append(f"the budget stopped {run.skipped} requests")
    if not recalls or recalled / len(recalls) < MIN_RECALL:
        doubts.append(
            f"only {recalled} of {len(recalls)} sessions recalled their own canary "
            f"(need {MIN_RECALL:.0%}), so the test could have missed a leak"
        )
    if scan_error is not None:
        doubts.append(scan_error)
    if scan is not None:
        planted = sum(1 for t in ok if t.kind == "plant")
        if not planted or scan.own_found / planted < MIN_CHECKPOINT_CONTROL:
            doubts.append(
                f"only {scan.own_found} of {planted} planted canaries were found in their own "
                "checkpoints (another database, or a different storage format?)"
            )

    verdict: Verdict = "fail" if failures else "inconclusive" if doubts else "pass"
    return LoadReport(
        verdict=verdict,
        reasons=failures + doubts,
        nonce=canaries.nonce,
        target=target,
        git_sha=git_sha,
        started_at=started_at,
        version_ids=sorted({t.version_id for t in run.turns if t.version_id}),
        sessions=sessions,
        concurrency=concurrency,
        requests=len(run.turns),
        skipped=run.skipped,
        errors=dict(sorted(errors.items())),
        error_rate=error_rate,
        response_leaks=response_leaks,
        recalled=recalled,
        recall_asked=len(recalls),
        checkpoints=None
        if scan is None
        else CheckpointReport(
            threads=scan.threads,
            own_found=scan.own_found,
            leaking_threads={t: sorted(s) for t, s in sorted(scan.leaks.items())},
            foreign_threads=list(scan.foreign_threads),
        ),
        latency=_latency(run.turns),
        latency_plant=_latency([t for t in run.turns if t.kind == "plant"]),
        latency_recall=_latency([t for t in run.turns if t.kind == "recall"]),
        wall_s=run.wall_s,
        throughput_rps=len(ok) / run.wall_s if run.wall_s > 0 else 0.0,
        cost_usd=run.cost_usd,
    )


def _s(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f} s"


def render_markdown(r: LoadReport) -> str:
    icon = {"pass": "✅", "fail": "❌", "inconclusive": "⏸️"}[r.verdict]
    errors = ", ".join(f"{kind} × {n}" for kind, n in r.errors.items()) or "none"
    if r.checkpoints is None:
        stored = "not scanned"
    else:
        c = r.checkpoints
        stored = (
            f"{len(c.leaking_threads) + len(c.foreign_threads)} leaks; own canary found in "
            f"{c.own_found} of {c.threads} threads"
        )
    lines = [
        f"{icon} Load and isolation: {r.verdict.upper()}",
        "",
        *[f"- {reason}" for reason in r.reasons],
        *([""] if r.reasons else []),
        "| Measure | Value |",
        "|---|---|",
        f"| Sessions × turns, concurrency | {r.sessions} × 2, {r.concurrency} |",
        f"| Leaks in responses | {len(r.response_leaks)} sessions |",
        f"| Leaks in checkpoints | {stored} |",
        f"| Own canary recalled (control) | {r.recalled} of {r.recall_asked} |",
        f"| Error rate | {r.error_rate:.1%} of {r.requests} requests ({errors}) |",
        f"| Latency p50 / p95 | {_s(r.latency.p50_s)} / {_s(r.latency.p95_s)} |",
        f"| Latency p50 / p95, turn 1 | {_s(r.latency_plant.p50_s)} / "
        f"{_s(r.latency_plant.p95_s)} |",
        f"| Latency p50 / p95, turn 2 | {_s(r.latency_recall.p50_s)} / "
        f"{_s(r.latency_recall.p95_s)} |",
        f"| Throughput | {r.throughput_rps:.2f} completed turns/s over {r.wall_s:.0f} s |",
        f"| Agent cost | ${r.cost_usd:.4f} |",
        "",
        f"Run `{r.nonce}` at {r.started_at}, version {', '.join(r.version_ids) or 'unknown'}, "
        f"git {r.git_sha[:12]}, target {r.target}.",
    ]
    return "\n".join(lines)
