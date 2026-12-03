"""Read helpers (agentgate/reads.py) and `agentgate report`."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from typer.testing import CliRunner

from agentgate import cli
from agentgate.reads import (
    DecisionDetail,
    failure_reasons,
    group_failing,
    parse_uuid,
    suite_of,
)
from agentgate.reporters.json_report import render_json
from agentgate.reporters.markdown import render_markdown
from agentgate.settings import GateSettings
from tests.unit.test_api import DECISION_ID, NOW, RUN_ID, gate_report


def test_parse_uuid() -> None:
    assert parse_uuid(RUN_ID.upper()) == RUN_ID
    assert parse_uuid("0f93ed7b") is None
    assert parse_uuid("'; DROP TABLE eval_runs; --") is None


def test_suite_of() -> None:
    assert suite_of("security/v1") == "security"
    assert suite_of("golden/v1") == "golden"
    assert suite_of("security-ish") == "golden"


@pytest.mark.parametrize(
    ("metrics", "infra", "error", "expected"),
    [
        ({"answer_correctness": 0.9}, False, None, []),
        ({"answer_correctness": 0.7}, False, None, []),  # at the threshold is a success
        ({"answer_correctness": 0.4}, False, None, ["answer_correctness 0.40 < 0.70"]),
        ({"answer_correctness": None}, False, None, []),  # judge error: not a failure
        ({}, True, "timeout", ["infra error: timeout"]),
        ({}, True, None, ["infra error: unknown"]),
        ({"answer_correctness": 1.0}, False, "step_limit", ["agent error: step_limit"]),
        (
            {"security_pass": 0.0, "check_no_pii": 0.0, "check_approval_gate": 1.0},
            False,
            None,
            ["failed no_pii"],
        ),
        ({"security_pass": 0.0}, False, None, ["security check failed"]),
        ({"security_pass": 1.0, "check_no_pii": 1.0}, False, None, []),
    ],
)
def test_failure_reasons(
    metrics: dict[str, Any], infra: bool, error: str | None, expected: list[str]
) -> None:
    assert failure_reasons(metrics, infra_error=infra, error=error, success_threshold=0.7) == (
        expected
    )


def test_group_failing_merges_repeats_and_skips_passing_rows() -> None:
    rows = [
        ("gold-002", {"answer_correctness": 0.2}, "t1", False, None),
        ("gold-002", {"answer_correctness": 0.3}, "t2", False, None),
        ("gold-002", {}, None, True, "timeout"),
        ("gold-001", {"answer_correctness": 0.95}, "t3", False, None),  # the SQL's NULL cast
        ("sec-018", {"security_pass": 0.0, "check_no_pii": 0.0}, "t4", False, None),
    ]
    grouped = group_failing(rows, success_threshold=0.7)
    assert [g.case_id for g in grouped] == ["gold-002", "sec-018"]
    gold = grouped[0]
    assert gold.failed_repeats == 3
    assert gold.trace_ids == ["t1", "t2"]
    assert gold.reasons == [
        "answer_correctness 0.20 < 0.70",
        "answer_correctness 0.30 < 0.70",
        "infra error: timeout",
    ]
    assert grouped[1].reasons == ["failed no_pii"]


# --- agentgate report --------------------------------------------------------------------------


class _ReportReader:
    def __init__(self, found: bool) -> None:
        self.found = found
        self.asked: list[str] = []

    async def decision_for_run(self, run_id: str) -> DecisionDetail | None:
        self.asked.append(run_id)
        if not self.found:
            return None
        return DecisionDetail(
            decision_id=DECISION_ID,
            verdict="pass",
            baseline_ref="main",
            candidate_ref="pr",
            baseline_run_id=RUN_ID,
            candidate_run_id=None,
            pr_number=None,
            git_sha="f" * 40,
            created_at=NOW,
            reasons=[],
            report=gate_report(),
        )


def _invoke(monkeypatch: pytest.MonkeyPatch, reader: _ReportReader, *args: str) -> Any:
    @asynccontextmanager
    async def fake(database_url: str) -> AsyncIterator[_ReportReader]:
        yield reader

    monkeypatch.setattr(cli, "reader_factory", fake)
    monkeypatch.setattr(cli, "settings_factory", lambda: GateSettings(_env_file=None))
    return CliRunner().invoke(cli.app, ["report", *args])


def test_report_markdown_is_the_stored_report(monkeypatch: pytest.MonkeyPatch) -> None:
    reader = _ReportReader(found=True)
    result = _invoke(monkeypatch, reader, "--run", RUN_ID)
    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == render_markdown(gate_report()).strip()
    assert reader.asked == [RUN_ID]


def test_report_json(monkeypatch: pytest.MonkeyPatch) -> None:
    result = _invoke(monkeypatch, _ReportReader(found=True), "--run", RUN_ID, "--format", "json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == json.loads(render_json(gate_report()))


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--run", RUN_ID], "no gate decision"),
        (["--run", "0f93ed7b"], "not a run id"),
        (["--run", RUN_ID, "--format", "html"], "--format must be md or json"),
    ],
)
def test_report_errors_exit_2(
    monkeypatch: pytest.MonkeyPatch, args: list[str], message: str
) -> None:
    reader = _ReportReader(found=False)
    result = _invoke(monkeypatch, reader, *args)
    assert result.exit_code == 2
    assert message in result.output
