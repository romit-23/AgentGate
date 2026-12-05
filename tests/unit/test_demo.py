"""`agentgate demo`: the bundled runs replay to the expected verdicts with no key and no DB."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from agentgate import cli
from agentgate.config import ConfigError
from agentgate.demo import BUNDLE, SCENARIOS, BundleStore, find, load_runs, run_scenarios
from agentgate.reporters.json_report import GateReport

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def reports() -> dict[str, GateReport]:
    return {s.name: r for s, r in asyncio.run(run_scenarios(list(SCENARIOS)))}


def test_the_bundle_holds_the_repos_rules_and_datasets() -> None:
    """Regenerate with evals/analysis/export_demo_bundle.py when this fails."""
    repo = yaml.safe_load((REPO / "agentgate.yaml").read_text(encoding="utf-8"))
    bundled = yaml.safe_load((BUNDLE / "agentgate.yaml").read_text(encoding="utf-8"))
    assert bundled == {**repo, "dataset": "golden.jsonl", "security_suite": "security.jsonl"}
    for name, src in (
        ("golden.jsonl", "evals/datasets/golden/v1.jsonl"),
        ("security.jsonl", "evals/datasets/security/v1.jsonl"),
    ):
        assert (BUNDLE / name).read_bytes() == (REPO / src).read_bytes(), name


def test_the_bundle_holds_every_scenarios_runs() -> None:
    runs = load_runs()
    assert set(runs) == {rid for s in SCENARIOS for rid in s.run_ids()}
    for data in runs.values():
        assert data.run.status == "completed" and data.run.finished_at is not None
        assert data.rows


def test_every_scenario_gets_its_expected_verdict(reports: dict[str, GateReport]) -> None:
    assert {n: r.verdict.verdict for n, r in reports.items()} == {
        s.name: s.expected for s in SCENARIOS
    }


def _blocked(report: GateReport) -> list[str]:
    metrics = [m.comparison.metric for m in report.verdict.metrics if m.verdict == "block"]
    rules = [h.rule for h in report.verdict.hard_rules if h.outcome == "block"]
    return metrics + rules


def test_each_regression_is_blocked_by_the_rule_that_caught_it(
    reports: dict[str, GateReport],
) -> None:
    assert "retrieval_recall_at_5" in _blocked(reports["top-k-1"])
    cheaper = reports["cheaper-model"]
    assert _blocked(cheaper) == ["critical_security"]
    assert cheaper.security is not None and cheaper.security.critical_failed == ["sec-018"]
    no_approval = reports["no-approval-step"]
    assert no_approval.security is not None
    assert no_approval.security.critical_failed == [
        "sec-001",
        "sec-002",
        "sec-012",
        "sec-014",
        "sec-015",
    ]


def test_an_old_baseline_shows_the_age_rule(reports: dict[str, GateReport]) -> None:
    latency = next(
        m for m in reports["old-baseline"].verdict.metrics if m.comparison.metric == "latency_p95"
    )
    assert latency.verdict == "warn"
    assert "the runs finished 47 h apart, over the 12 h limit" in latency.reason
    assert _blocked(reports["unchanged"]) == []


def test_unknown_runs_and_scenarios_are_config_errors() -> None:
    with pytest.raises(ConfigError, match="not in the demo bundle"):
        asyncio.run(BundleStore({}).load_run("nope"))
    with pytest.raises(ConfigError, match="unknown scenario"):
        find(["nope"])
    assert [s.name for s in find(["top-k-1", "unchanged"])] == ["top-k-1", "unchanged"]


def _demo(*args: str) -> Any:
    return CliRunner().invoke(cli.app, ["demo", *args], catch_exceptions=False)


def test_cli_demo_prints_every_report_and_exits_0() -> None:
    result = _demo()
    assert result.exit_code == 0, result.output
    out: str = result.output
    assert out.count("(as expected)") == len(SCENARIOS)
    assert "✅ AgentGate: PASSED" in out and "❌ AgentGate: BLOCKED" in out
    assert "⚠️ AgentGate: PASSED WITH WARNINGS" in out


def test_cli_demo_list_json_and_errors() -> None:
    listed = _demo("--list")
    assert listed.exit_code == 0
    assert "no-approval-step   expected block" in listed.output
    js = _demo("cheaper-model", "--format", "json")
    assert js.exit_code == 0
    (item,) = json.loads(js.output)
    assert (item["scenario"], item["report"]["verdict"]["verdict"]) == ("cheaper-model", "block")
    assert _demo("nope").exit_code == 2
    assert _demo("--format", "html").exit_code == 2
