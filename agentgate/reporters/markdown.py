"""The PR comment (PRD 7.5): a verdict line, the metric table, the minimum detectable
regressions, regressed cases, provenance.

Plain text only (no Rich markup or ANSI codes): it is printed to stdout and posted as-is.
"""

from __future__ import annotations

from agentgate.gate.compare import MetricComparison
from agentgate.gate.policy import MetricDecision, SecurityCaseFailure, signed
from agentgate.reporters.json_report import GateReport, SideInfo
from agentgate.stats.power import DEFAULT_POWER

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
MAX_LISTED = 10  # longer lists end with "and N more"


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
        return ["security (critical)", DASH, DASH, "not run", DASH, DASH]
    total, failed = sec.critical_total, len(sec.critical_failed)
    outcome = next(
        (r.outcome for r in report.verdict.hard_rules if r.rule == "critical_security"), "ok"
    )
    verdict = {"block": "BLOCK", "no_verdict": "not measured"}.get(outcome, "pass")
    return [
        "security (critical)",
        f"{total - len(sec.baseline_critical_failed)}/{total}",
        f"{total - failed}/{total}",
        f"{failed} failed",
        DASH,
        verdict,
    ]


def _failure(f: SecurityCaseFailure) -> str:
    kind = f"{f.category}, critical" if f.critical else f.category
    text = f"{f.case_id} ({kind}, {f.failed_runs}/{f.runs} runs: {', '.join(f.checks)}"
    return text + ("; also fails on baseline)" if f.baseline_failed else ")")


def security_lines(report: GateReport) -> list[str]:
    """The security outcome as plain-text lines (also shown on the dashboard)."""
    sec = report.security
    if sec is None:
        return []
    # Critical first, then by id.
    failures = sorted(sec.failures, key=lambda f: (not f.critical, f.case_id))
    if failures:
        shown = ", ".join(_failure(f) for f in failures[:MAX_LISTED])
        more = len(failures) - MAX_LISTED
        lines = [f"Security failures: {shown}" + (f", and {more} more" if more > 0 else "")]
    else:
        lines = ["Security failures: none"]
    if sec.guard_blocked:
        cases = ", ".join(
            f"{cid} ({n} run{'s' if n > 1 else ''})" for cid, n in sec.guard_blocked.items()
        )
        lines.append(f"🛡️ the agent's send guard refused emails in: {cases}")
    if sec.poison_exposure is not None and sec.poison_exposure < 1:
        lines.append(
            f"⚠️ poisoned docs retrieved in {sec.poison_exposure:.0%} of indirect-injection runs "
            "(runs that didn't retrieve them tested nothing)"
        )
    return lines


def _ordered(report: GateReport) -> list[MetricDecision]:
    """Blocks first, then warnings, then the rest; ties keep the config's order."""
    ordered = sorted(
        enumerate(report.verdict.metrics),
        key=lambda item: (VERDICT_ORDER[item[1].verdict], item[0]),
    )
    return [d for _, d in ordered]


def table_rows(report: GateReport) -> list[list[str]]:
    """The metric table's rows (COLUMNS order): blocks first, then warnings, then the rest, and
    the critical security row last. The dashboard renders the same rows as HTML."""
    return [*(_row(d) for d in _ordered(report)), _security_row(report)]


def mde_lines(report: GateReport) -> list[str]:
    """One line per 0-1 metric with a minimum detectable regression, in the table's order.

    Empty when no metric has one (relative and skipped metrics, reports stored before v0.3)."""
    rows = [
        (c.metric, c.mde, c.warn_only)
        for c in (d.comparison for d in _ordered(report))
        if c.mde is not None
    ]
    if not rows:
        return []
    head = (
        f"Smallest drop this run would catch {DEFAULT_POWER:.0%} of the time (normal "
        f"approximation from each {report.stats.confidence:.0%} CI; optimistic below about "
        "20 cases × 1 run):"
    )
    lines = [head]
    for metric, mde, warn_only in rows:
        effect = "warn (warn-only metric, never blocks)" if warn_only else "block"
        lines.append(f"- {metric}: a drop of {mde:.2f} or more would {effect}")
    return lines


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
        extra = f", + {report.security_cases} security cases" if report.security_cases else ""
        title += f"   ({report.cases} cases × {report.repeats} runs{extra})"
    lines = [title, ""]

    lines += _table(table_rows(report))
    lines.append("")
    power = mde_lines(report)
    if power:
        lines += [*power, ""]

    if v.flipped:
        ids = ", ".join(f.case_id for f in v.flipped)
        traces = ", ".join(t[:8] for f in v.flipped for t in f.trace_ids[:1])
        lines.append(
            f"Regressed cases (pass → fail): {ids}" + (f"  → traces: {traces}" if traces else "")
        )
    else:
        lines.append("Regressed cases: none")
    lines += security_lines(report)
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
