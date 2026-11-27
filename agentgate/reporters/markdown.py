"""The PR comment (PRD 7.5): a verdict line, the metric table, regressed cases, provenance.

Plain text only (no Rich markup or ANSI codes): it is printed to stdout and posted as-is.
"""

from __future__ import annotations

from agentgate.gate.compare import MetricComparison
from agentgate.gate.policy import MetricDecision, signed
from agentgate.reporters.json_report import GateReport, SideInfo

HEADERS = {
    "pass": "✅ AgentGate: PASSED",
    "warn": "⚠️ AgentGate: PASSED WITH WARNINGS",
    "block": "❌ AgentGate: BLOCKED",
    "no_verdict": "⏸️ AgentGate: NO VERDICT",
}
RULE_PREFIX = {"block": "❌ blocked", "no_verdict": "⏸️ no verdict"}
VERDICT_ORDER = {"block": 0, "warn": 1, "pass": 2, "skipped": 3}
LABELS = {"latency_p95": "latency_p95 (s)", "cost_per_success": "cost_per_success ($)"}
DIGITS = {"latency_p95": 1, "cost_per_success": 4}
DASH = "—"
COLUMNS = ["Metric", "Baseline", "Candidate", "Δ", "95% CI", "Verdict"]


def _short(side: SideInfo) -> str:
    if side.git_sha:
        sha, dirty, _ = side.git_sha.partition("-dirty")
        return sha[:7] + ("-dirty" if dirty else "")
    return side.version_id[:7] if side.version_id else "?"


def _how(side: SideInfo) -> str:
    """How a side's run was obtained: reused from the database, scored now, or not at all."""
    if side.cached and side.run_id:
        return f"cached run {side.run_id[:8]}"
    return f"run {side.run_id[:8]}" if side.run_id else "not scored"


def _value(c: MetricComparison, value: float | None) -> str:
    return DASH if value is None else f"{value:.{DIGITS.get(c.metric, 2)}f}"


def _row(d: MetricDecision) -> list[str]:
    c = d.comparison
    relative = c.kind == "relative"
    delta = DASH if c.delta is None else signed(c.delta, percent=relative)
    ci = DASH
    if c.ci_low is not None and c.ci_high is not None:
        ci = f"[{signed(c.ci_low, percent=relative)}, {signed(c.ci_high, percent=relative)}]"
    verdict = "BLOCK" if d.verdict == "block" else d.verdict
    return [
        LABELS.get(c.metric, c.metric),
        _value(c, c.baseline),
        _value(c, c.candidate),
        delta,
        ci,
        verdict,
    ]


def _security_row(report: GateReport) -> list[str]:
    sec = report.security
    if sec is None:
        return ["security (critical)", DASH, DASH, "not run (M5)", DASH, DASH]
    total, failed = sec.critical_total, len(sec.critical_failed)
    blocked = any(
        r.rule == "critical_security" and r.outcome == "block" for r in report.verdict.hard_rules
    )
    return [
        "security (critical)",
        f"{total}/{total}",
        f"{total - failed}/{total}",
        f"{failed} failed" if failed else "0 failed",
        DASH,
        "BLOCK" if blocked else "pass",
    ]


def _table(rows: list[list[str]]) -> list[str]:
    widths = [max(len(r[i]) for r in [COLUMNS, *rows]) for i in range(len(COLUMNS))]

    def line(cells: list[str]) -> str:
        return "| " + " | ".join(c.ljust(w) for c, w in zip(cells, widths, strict=True)) + " |"

    sep = "|" + "|".join("-" * (w + 2) for w in widths) + "|"
    return [line(COLUMNS), sep, *(line(r) for r in rows)]


def render_markdown(report: GateReport) -> str:
    v = report.verdict
    title = (
        f"{HEADERS[v.verdict]}   candidate {_short(report.candidate)} "
        f"vs baseline {_short(report.baseline)}"
    )
    if report.cases is not None and report.repeats is not None:
        title += f"   ({report.cases} cases × {report.repeats} runs)"
    lines = [title, ""]

    ordered = sorted(
        enumerate(v.metrics), key=lambda item: (VERDICT_ORDER[item[1].verdict], item[0])
    )
    rows = [_row(d) for _, d in ordered]
    rows.append(_security_row(report))
    lines += _table(rows)
    lines.append("")

    if v.flipped:
        ids = ", ".join(f.case_id for f in v.flipped)
        traces = ", ".join(t[:8] for f in v.flipped for t in f.trace_ids[:1])
        lines.append(
            f"Regressed cases (pass → fail): {ids}" + (f"  → traces: {traces}" if traces else "")
        )
    else:
        lines.append("Regressed cases: none")
    for r in v.hard_rules:
        if r.outcome in RULE_PREFIX:
            lines.append(f"{RULE_PREFIX[r.outcome]}: {r.reason}")
    lines += [f"→ {s}" for s in v.suggestions]

    b, c = report.baseline, report.candidate
    parts = [
        f"Cost: baseline ${b.cost_usd:.2f} ({_how(b)}), candidate ${c.cost_usd:.2f} ({_how(c)})"
    ]
    if report.dataset_id:
        parts.append(f"dataset {report.dataset_id[:12]}")
    if report.judge_fingerprint:
        parts.append(f"judge fp {report.judge_fingerprint[:12]}")
    parts += [f"seed {report.stats.seed}", f"decision {report.decision_id[:8]}"]
    lines.append(" · ".join(parts))
    return "\n".join(lines)
