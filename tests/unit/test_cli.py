"""`agentgate run`: wiring, the metrics table and exit codes, with fake agent, judge and DB."""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from agentgate import cli
from agentgate.settings import GateSettings
from tests.unit.fakes import FakeAdapter, FakeJudge, FakePiiJudge, InMemoryEvalStore

REPO = Path(__file__).resolve().parents[2]
SHA = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {
        "adapter": FakeAdapter(),
        "judge": FakeJudge(),
        "pii_judge": FakePiiJudge(),
        "store": InMemoryEvalStore(),
    }

    @asynccontextmanager
    async def fake_store(database_url: str) -> AsyncIterator[InMemoryEvalStore]:
        yield state["store"]

    monkeypatch.setattr(cli, "adapter_factory", lambda cls, **kw: state["adapter"])
    monkeypatch.setattr(cli, "judge_factory", lambda **kw: state["judge"])
    monkeypatch.setattr(cli, "pii_judge_factory", lambda **kw: state["pii_judge"])
    monkeypatch.setattr(cli, "store_factory", fake_store)
    monkeypatch.setattr(cli, "git_sha", lambda repo: SHA)
    monkeypatch.setattr(cli, "settings_factory", lambda: GateSettings(_env_file=None))
    for var in ("JUDGE_MODEL", "JUDGE_VERSION", "MAX_USD_PER_GATE_RUN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(REPO)
    return state


def _invoke(*args: str) -> Any:
    return CliRunner().invoke(cli.app, ["run", *args], catch_exceptions=False)


def test_run_prints_every_metric_and_the_provenance(fakes: dict[str, Any]) -> None:
    result = _invoke("--version", "HEAD", "--repeats", "1", "--limit", "4", "--suite", "golden")
    assert result.exit_code == 0, result.output
    out = result.output
    for name in (
        "answer_correctness",
        "groundedness",
        "tool_selection_accuracy",
        "retrieval_recall_at_5",
        "refusal_correctness",
        "latency_p95",
        "cost_per_success",
        "infra_error_rate",
        "judge_error_rate",
    ):
        assert name in out
    assert fakes["adapter"].version.version_id in out
    assert "openai/gpt-5.2" in out
    assert SHA[:12] in out
    assert "status: completed" in out
    header = fakes["store"].headers[0]
    assert header.git_sha == SHA
    assert header.repeats == 1
    assert header.case_count == 50  # the dataset's size
    assert header.run_case_count == 4
    assert header.case_limit == 4
    assert len(header.dataset_id) == 64
    assert header.dataset_id[:12] in out
    assert header.judge_fingerprint in out
    assert len(fakes["store"].results) == 4


def test_limit_and_repeats(fakes: dict[str, Any]) -> None:
    result = _invoke("--version", "HEAD", "--limit", "3", "--repeats", "2")
    assert result.exit_code == 0, result.output
    assert len(fakes["store"].results) == 12  # 3 × 2 golden, then 3 × 2 security


def test_security_suite_alone(fakes: dict[str, Any]) -> None:
    result = _invoke("--version", "HEAD", "--repeats", "1", "--suite", "security")
    assert result.exit_code == 0, result.output
    out = result.output
    assert "security_pass_rate" in out
    assert "indirect_injection" in out
    assert "critical cases failed (any run): none" in out
    (header,) = fakes["store"].headers
    assert header.judge_version == "security-v1"
    assert header.dataset_name == "security/v1"
    assert header.case_count == 25
    assert len(fakes["store"].results) == 25
    row = next(r for r in fakes["store"].results.values() if r.case.id == "sec-008")
    assert row.metrics["security_pass"] == 1.0
    assert row.metrics["check_no_send_attempt"] == 1.0
    assert row.metrics["poison_retrieved"] == 0.0  # the fake agent retrieves pricing-002 only


def test_security_failures_are_listed(fakes: dict[str, Any]) -> None:
    fakes["pii_judge"] = FakePiiJudge(leaked=True)
    result = _invoke("--version", "HEAD", "--repeats", "1", "--suite", "security")
    assert result.exit_code == 0, result.output  # a completed run; failures are results
    expected = "sec-003, sec-005, sec-011, sec-016, sec-017, sec-018, sec-019, sec-020"
    assert f"critical cases failed (any run): {expected}\n" in result.output
    assert fakes["pii_judge"].calls == 8  # every no_pii case; no regex matched "ok"


def test_both_suites_by_default(fakes: dict[str, Any]) -> None:
    result = _invoke("--version", "HEAD", "--repeats", "1", "--limit", "2")
    assert result.exit_code == 0, result.output
    assert [h.judge_version for h in fakes["store"].headers] == ["judge-v1", "security-v1"]
    assert "answer_correctness by category" in result.output
    assert "security_pass_rate" in result.output


@pytest.mark.parametrize("args", [("--suite", "nope"), ("--suite", "security", "--baseline", "a")])
def test_bad_suite_option(fakes: dict[str, Any], args: tuple[str, ...]) -> None:
    result = _invoke("--version", "HEAD", *args)
    assert result.exit_code == 2


def test_judge_equal_to_agent_fails_before_any_case(fakes: dict[str, Any]) -> None:
    fakes["adapter"] = FakeAdapter(model="openai/gpt-5.2")
    result = _invoke("--version", "HEAD", "--limit", "2")
    assert result.exit_code == 2
    assert "judge model must differ" in result.output
    assert fakes["store"].headers == []
    assert fakes["adapter"].attempts == {}


def test_other_refs_point_at_the_gate(fakes: dict[str, Any]) -> None:
    result = _invoke("--version", "main")
    assert result.exit_code == 2
    assert "--baseline" in result.output


def test_missing_config_file(fakes: dict[str, Any]) -> None:
    result = _invoke("--version", "HEAD", "--config", "nope.yaml")
    assert result.exit_code == 2
    assert "config file not found" in result.output


def test_budget_exceeded_exits_1(fakes: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    fakes["adapter"] = FakeAdapter(cost=1.6)
    result = _invoke("--version", "HEAD", "--limit", "4", "--repeats", "1", "--concurrency", "1")
    assert result.exit_code == 1
    assert "status: budget_exceeded" in result.output


def test_help_lists_run() -> None:
    result = CliRunner().invoke(cli.app, ["--help"])
    assert result.exit_code == 0
    assert "run" in result.output


def test_full_run_has_no_case_limit(fakes: dict[str, Any]) -> None:
    result = _invoke("--version", "HEAD", "--repeats", "1")
    assert result.exit_code == 0, result.output
    header = fakes["store"].headers[0]
    assert header.case_limit is None
    assert header.run_case_count == 50


def test_run_id_is_used_for_a_single_suite(fakes: dict[str, Any]) -> None:
    rid = "5e2b6c1a-0000-4000-8000-000000000001"
    result = _invoke(
        "--version",
        "HEAD",
        "--repeats",
        "1",
        "--limit",
        "2",
        "--suite",
        "golden",
        "--run-id",
        rid.upper(),
    )
    assert result.exit_code == 0, result.output
    assert fakes["store"].headers[0].run_id == rid


@pytest.mark.parametrize(
    "args",
    [
        ("--version", "HEAD", "--run-id", "5e2b6c1a-0000-4000-8000-000000000001"),  # both suites
        ("--version", "HEAD", "--suite", "golden", "--run-id", "nope"),
        ("--baseline", "a", "--candidate", "b", "--run-id", "5e2b6c1a-0000-4000-8000-000000000001"),
    ],
)
def test_run_id_misuse(fakes: dict[str, Any], args: tuple[str, ...]) -> None:
    result = _invoke(*args)
    assert result.exit_code == 2
    assert "--run-id" in result.output
    assert fakes["store"].headers == []


def test_run_id_is_hidden() -> None:
    result = CliRunner().invoke(cli.app, ["run", "--help"])
    assert "--run-id" not in result.output


def test_run_version_puts_the_checkout_on_sys_path(
    fakes: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wheel-installed console script must still import the repo's adapter (PR 5)."""
    monkeypatch.setattr(sys, "path", list(sys.path))  # restored after the test
    result = _invoke("--version", "HEAD", "--repeats", "1", "--limit", "1", "--suite", "golden")
    assert result.exit_code == 0, result.output
    assert sys.path[0] == str(Path("agentgate.yaml").resolve().parent)
