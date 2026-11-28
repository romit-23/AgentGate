"""Turn a gate report into what a PR shows: one comment body and a check conclusion (ADR 0007).

Pure functions: no I/O. agentgate/ci/github.py posts the results.

| verdict    | check                                   | exit |
|------------|-----------------------------------------|------|
| pass       | success                                 | 0    |
| warn       | success (failure with fail_on_warn)     | 0/1  |
| block      | failure                                 | 1    |
| no_verdict | neutral (PRD 17: infra noise is neutral) | 0    |
| no report  | failure (the gate itself failed to run) | 1    |
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from agentgate.reporters.json_report import GateReport

MARKER = "<!-- agentgate:report -->"
MAX_BODY = 65_000  # GitHub caps comment bodies at 65,536 characters
MAX_SUMMARY = 60_000  # check-run output.summary caps at 65,535
TRUNCATED = "\n\n… (truncated; the full report is in the workflow run)"
Conclusion = Literal["success", "failure", "neutral"]


class Outcome(BaseModel):
    conclusion: Conclusion
    exit_code: int
    title: str


def _first_reason(report: GateReport) -> str | None:
    v = report.verdict
    for m in v.metrics:
        if m.verdict == "block":
            return f"{m.comparison.metric}: {m.reason}"
    for r in v.hard_rules:
        if r.outcome in ("block", "no_verdict"):
            return r.reason
    for m in v.metrics:
        if m.verdict == "warn":
            return f"{m.comparison.metric}: {m.reason}"
    return None


def outcome(report: GateReport, *, fail_on_warn: bool) -> Outcome:
    verdict = report.verdict.verdict
    reason = _first_reason(report)
    if verdict == "block":
        return Outcome(
            conclusion="failure", exit_code=1, title=f"blocked: {reason or 'see report'}"
        )
    if verdict == "no_verdict":
        return Outcome(conclusion="neutral", exit_code=0, title=f"no verdict: {reason or ''}")
    if verdict == "warn":
        failing = fail_on_warn
        return Outcome(
            conclusion="failure" if failing else "success",
            exit_code=1 if failing else 0,
            title=f"passed with warnings: {reason or ''}".rstrip(": "),
        )
    return Outcome(conclusion="success", exit_code=0, title="passed")


def _footer(run_url: str | None, head_sha: str) -> str:
    parts = [f"updated for {head_sha[:7]}"]
    if run_url:
        parts.insert(0, f"[workflow run]({run_url})")
    return "<sub>" + " · ".join(parts) + "</sub>"


def comment_body(markdown: str, *, run_url: str | None, head_sha: str) -> str:
    """The marker on the first line, the report as-is, a footer; never over MAX_BODY."""
    footer = _footer(run_url, head_sha)
    head = MARKER + "\n"
    room = MAX_BODY - len(head) - len(footer) - 2
    if len(markdown) > room:
        markdown = markdown[: room - len(TRUNCATED)] + TRUNCATED
    return f"{head}{markdown}\n\n{footer}"


def summary(markdown: str) -> str:
    """The check run's summary: the report, truncated to GitHub's limit."""
    if len(markdown) <= MAX_SUMMARY:
        return markdown
    return markdown[: MAX_SUMMARY - len(TRUNCATED)] + TRUNCATED


def crashed_body(*, run_url: str | None, head_sha: str, detail: str) -> str:
    text = (
        "❌ AgentGate: the gate failed to run\n\n"
        f"No report was produced ({detail}). This is not a verdict on the change: "
        "open the workflow run for the error."
    )
    return comment_body(text, run_url=run_url, head_sha=head_sha)


def no_changes_body(*, run_url: str | None, head_sha: str, paths: str) -> str:
    text = (
        "✅ AgentGate: nothing to gate\n\n"
        f"This pull request no longer changes the agent (`{paths}`) compared with its base, "
        "so there is nothing to score. Any earlier report on this pull request no longer applies."
    )
    return comment_body(text, run_url=run_url, head_sha=head_sha)


def skipped_summary(reason: str) -> str:
    return (
        "⏸️ AgentGate skipped\n\n"
        f"{reason}\n\n"
        "Forked pull requests don't receive repository secrets, so the gate can't call the "
        "model provider, and their read-only token can't comment either. A maintainer can run "
        "the gate from a branch in this repository."
    )
