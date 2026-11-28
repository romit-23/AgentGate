"""Verdict -> check conclusion, comment bodies, and the `agentgate ci-publish` command."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from agentgate import cli
from agentgate.ci import publish
from agentgate.ci.github import GitHubError
from agentgate.config import StatsSection
from agentgate.gate.compare import MetricComparison
from agentgate.gate.policy import GateVerdict, HardRuleResult, MetricDecision
from agentgate.reporters.json_report import GateReport, SideInfo, render_json


def _report(verdict: str, *, metric_verdict: str = "pass", rule: str | None = None) -> GateReport:
    comparison = MetricComparison(
        metric="tool_selection_accuracy",
        kind="absolute",
        baseline=0.99,
        candidate=0.81,
        delta=-0.18,
        ci_low=-0.29,
        ci_high=-0.09,
        n_cases=50,
    )
    rules = []
    if rule is not None:
        rules.append(HardRuleResult(rule="run_status", outcome="no_verdict", reason=rule))
    return GateReport(
        decision_id="d" * 36,
        verdict=GateVerdict.model_validate(
            {
                "verdict": verdict,
                "metrics": [
                    MetricDecision(
                        comparison=comparison, verdict=metric_verdict, reason="−0.18 is worse"
                    )
                ],
                "hard_rules": rules,
                "flipped": [],
                "suggestions": [],
            }
        ),
        baseline=SideInfo(ref="base"),
        candidate=SideInfo(ref="head"),
        stats=StatsSection(),
        created_at="2026-11-29T10:00:00+00:00",
    )


@pytest.mark.parametrize(
    ("verdict", "metric_verdict", "fail_on_warn", "conclusion", "code"),
    [
        ("pass", "pass", False, "success", 0),
        ("warn", "warn", False, "success", 0),
        ("warn", "warn", True, "failure", 1),
        ("block", "block", False, "failure", 1),
        ("block", "block", True, "failure", 1),
        ("no_verdict", "pass", True, "neutral", 0),
    ],
)
def test_outcome_table(
    verdict: str, metric_verdict: str, fail_on_warn: bool, conclusion: str, code: int
) -> None:
    rule = "budget exceeded" if verdict == "no_verdict" else None
    out = publish.outcome(
        _report(verdict, metric_verdict=metric_verdict, rule=rule), fail_on_warn=fail_on_warn
    )
    assert (out.conclusion, out.exit_code) == (conclusion, code)


def test_titles_name_the_reason() -> None:
    blocked = publish.outcome(_report("block", metric_verdict="block"), fail_on_warn=False)
    assert blocked.title == "blocked: tool_selection_accuracy: −0.18 is worse"
    nv = publish.outcome(_report("no_verdict", rule="budget exceeded"), fail_on_warn=False)
    assert nv.title == "no verdict: budget exceeded"
    assert publish.outcome(_report("pass"), fail_on_warn=False).title == "passed"


def test_comment_body_marker_footer_and_truncation() -> None:
    body = publish.comment_body("x" * 80_000, run_url="https://gh/run/1", head_sha="abcdef123")
    assert body.startswith(publish.MARKER + "\n")
    assert len(body) <= publish.MAX_BODY
    assert "(truncated; the full report is in the workflow run)" in body
    assert body.endswith("<sub>[workflow run](https://gh/run/1) · updated for abcdef1</sub>")
    short = publish.comment_body("report", run_url=None, head_sha="abcdef123")
    assert short == f"{publish.MARKER}\nreport\n\n<sub>updated for abcdef1</sub>"


def test_crashed_and_skipped_texts() -> None:
    body = publish.crashed_body(run_url=None, head_sha="a" * 40, detail="FileNotFoundError")
    assert body.startswith(publish.MARKER) and "failed to run" in body
    assert "not a verdict" in body
    assert "Forked pull requests" in publish.skipped_summary("no secrets")


# --- the command --------------------------------------------------------------------------


class FakeClient:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.comments: list[tuple[int, str]] = []
        self.checks: list[dict[str, Any]] = []
        self.closed = False

    def find_comment(self, pr: int, marker: str) -> int | None:
        return 1 if self.comments else None

    def upsert_comment(self, pr: int, body: str, marker: str) -> tuple[int, bool]:
        if self.fail:
            raise GitHubError("GitHub POST /repos/{repo}/issues/{pr}/comments failed (HTTP 403)")
        self.comments.append((pr, body))
        return 1, True

    def create_check_run(self, **kw: Any) -> int:
        self.checks.append(kw)
        return 2

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def ci(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    client = FakeClient()
    state: dict[str, Any] = {"client": client, "dir": tmp_path, "factory_args": []}

    def factory(token: str, repo: str, api_url: str) -> FakeClient:
        state["factory_args"].append((token, repo, api_url))
        return state["client"]  # type: ignore[no-any-return]

    monkeypatch.setattr(cli, "github_client_factory", factory)
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setenv("GITHUB_REPOSITORY", "romit-23/AgentGate")
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    return state


def _publish(ci: dict[str, Any], report: GateReport | None, *args: str) -> Any:
    d: Path = ci["dir"]
    js, md = d / "r.json", d / "r.md"
    if report is not None:
        js.write_text(render_json(report))
        md.write_text("❌ AgentGate: BLOCKED …")
    return CliRunner().invoke(
        cli.app,
        [
            "ci-publish",
            "--report-json",
            str(js),
            "--report-md",
            str(md),
            "--pr",
            "7",
            "--head-sha",
            "b" * 40,
            *args,
        ],
        catch_exceptions=False,
    )


def test_block_posts_comment_and_failure_check(ci: dict[str, Any]) -> None:
    result = _publish(ci, _report("block", metric_verdict="block"))
    assert result.exit_code == 1, result.output
    client: FakeClient = ci["client"]
    ((pr, body),) = client.comments
    assert pr == 7 and body.startswith(publish.MARKER)
    assert "https://github.com/romit-23/AgentGate/actions/runs/123" in body
    (check,) = client.checks
    assert check["conclusion"] == "failure" and check["name"] == "AgentGate"
    assert check["head_sha"] == "b" * 40
    assert client.closed
    assert ci["factory_args"] == [("tok", "romit-23/AgentGate", "https://api.github.com")]
    assert "BLOCKED" in (ci["dir"] / "summary.md").read_text()


def test_no_verdict_is_neutral_and_green(ci: dict[str, Any]) -> None:
    result = _publish(ci, _report("no_verdict", rule="provider noise"))
    assert result.exit_code == 0, result.output
    assert ci["client"].checks[0]["conclusion"] == "neutral"


def test_fail_on_warn(ci: dict[str, Any]) -> None:
    report = _report("warn", metric_verdict="warn")
    assert _publish(ci, report).exit_code == 0
    assert _publish(ci, report, "--fail-on-warn").exit_code == 1


def test_missing_report_is_a_crashed_run(ci: dict[str, Any]) -> None:
    result = _publish(ci, None)
    assert result.exit_code == 1
    client: FakeClient = ci["client"]
    assert "failed to run" in client.comments[0][1]
    assert client.checks[0]["conclusion"] == "failure"


def test_posting_failure_fails_the_job(ci: dict[str, Any]) -> None:
    ci["client"] = FakeClient(fail=True)
    result = _publish(ci, _report("pass"))
    assert result.exit_code == 1
    assert "could not post the verdict" in result.output
    assert "tok" not in result.output


def test_needs_a_token(ci: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GITHUB_TOKEN")
    assert _publish(ci, _report("pass")).exit_code == 2


def test_no_changes_is_green_and_adds_no_comment(ci: dict[str, Any]) -> None:
    result = _publish(ci, None, "--no-changes")
    assert result.exit_code == 0, result.output
    client: FakeClient = ci["client"]
    assert client.comments == []  # an unrelated PR gets a check, not a comment
    (check,) = client.checks
    assert check["conclusion"] == "success"
    assert check["title"] == "no changes to the agent since the base"


def test_no_changes_updates_an_earlier_report(ci: dict[str, Any]) -> None:
    client: FakeClient = ci["client"]
    client.comments.append((7, f"{publish.MARKER}\n❌ AgentGate: BLOCKED"))
    result = _publish(ci, None, "--no-changes", "--paths", "agents/ prompts/")
    assert result.exit_code == 0, result.output
    body = client.comments[-1][1]
    assert body.startswith(publish.MARKER)
    assert "nothing to gate" in body and "`agents/ prompts/`" in body
