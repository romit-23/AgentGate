"""The gate end to end with fakes: `run --baseline/--candidate`, `compare`, the `_score` worker."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from agentgate import cli
from agentgate.gate.data import RunData, SuiteResult, WorkerResult
from agentgate.gate.orchestrate import WorkerFailed, WorkerRequest, parse_env, worker_argv
from agentgate.gate.versions import Materialized
from agentgate.reporters.json_report import GateReport
from agentgate.settings import GateSettings
from tests.unit.fakes import (
    FakeAdapter,
    FakeJudge,
    FakePiiJudge,
    InMemoryEvalStore,
    InMemoryGateStore,
    make_run_data,
    make_security_run_data,
)

REPO = Path(__file__).resolve().parents[2]
BASE_SHA = "a" * 40
CAND_SHA = "b" * 40
VERSION = FakeAdapter().version


def _result(
    outcome: str, run_id: str | None = None, *, security: SuiteResult | None = None, **kw: Any
) -> WorkerResult:
    if security is None and run_id is not None and outcome in ("completed", "cached"):
        security = SuiteResult(outcome=outcome, run_id=f"{run_id}-sec")
    return WorkerResult.model_validate(
        {"outcome": outcome, "run_id": run_id, "version": VERSION, "security": security, **kw}
    )


class FakeWorker:
    """Plays both scoring workers: stores the side's run and returns its WorkerResult."""

    def __init__(self, store: InMemoryGateStore) -> None:
        self.store = store
        self.requests: list[WorkerRequest] = []
        self.results: dict[str, WorkerResult | Exception] = {
            "baseline": _result("completed", "run-base", cost_usd=0.3, judge_cost_usd=1.4),
            "candidate": _result("completed", "run-cand", cost_usd=0.3, judge_cost_usd=1.4),
        }
        self.runs: dict[str, RunData] = {
            "baseline": make_run_data("run-base"),
            "candidate": make_run_data("run-cand"),
        }
        self.security_runs: dict[str, RunData] = {
            "baseline": make_security_run_data("run-base-sec"),
            "candidate": make_security_run_data("run-cand-sec"),
        }

    async def __call__(self, req: WorkerRequest) -> WorkerResult:
        self.requests.append(req)
        result = self.results[req.side]
        if isinstance(result, Exception):
            raise result
        if result.run_id is not None:
            self.store.add(self.runs[req.side])
        if result.security is not None and result.security.run_id is not None:
            sec = self.security_runs[req.side]
            run = sec.run.model_copy(update={"run_id": result.security.run_id})
            self.store.add(RunData(run=run, rows=sec.rows))
        return result


@contextmanager
def fake_materialize(
    repo: Path, *, baseline: str, candidate: str, adapter: str
) -> Iterator[tuple[Materialized, Materialized]]:
    yield (
        Materialized(label=baseline, root=REPO, git_sha=BASE_SHA, is_worktree=True),
        Materialized(label=candidate, root=REPO, git_sha=CAND_SHA, is_worktree=True),
    )


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    store = InMemoryGateStore()
    worker = FakeWorker(store)
    state: dict[str, Any] = {"store": store, "worker": worker}

    @asynccontextmanager
    async def fake_gate_store(database_url: str) -> AsyncIterator[InMemoryGateStore]:
        yield store

    monkeypatch.setattr(cli, "gate_store_factory", fake_gate_store)
    monkeypatch.setattr(cli, "score_worker", worker)
    monkeypatch.setattr(cli, "materialize_refs", fake_materialize)
    monkeypatch.setattr(cli, "git_sha", lambda repo: "c" * 40)
    monkeypatch.setattr(cli, "settings_factory", lambda: GateSettings(_env_file=None))
    for var in ("JUDGE_MODEL", "JUDGE_VERSION", "MAX_USD_PER_GATE_RUN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(REPO)
    return state


def _gate(*args: str) -> Any:
    return CliRunner().invoke(
        cli.app,
        ["run", "--baseline", "main", "--candidate", "feature", *args],
        catch_exceptions=False,
    )


def test_identical_versions_pass(gate: dict[str, Any]) -> None:
    result = _gate()
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("✅ AgentGate: PASSED   candidate bbbbbbb vs baseline aaaaaaa")
    assert "(50 cases × 3 runs, + 25 security cases)" in result.output
    assert "| security (critical)" in result.output
    assert "Security failures: none" in result.output
    decision = gate["store"].decisions[0]
    assert decision.verdict == "pass"
    assert (decision.baseline_run_id, decision.candidate_run_id) == ("run-base", "run-cand")
    assert (decision.baseline_ref, decision.candidate_ref) == ("main", "feature")
    assert decision.git_sha == "c" * 40
    assert decision.seed == 20261127 and decision.resamples == 10_000
    assert decision.report["verdict"]["verdict"] == "pass"


def test_a_regression_blocks(gate: dict[str, Any]) -> None:
    gate["worker"].runs["candidate"] = make_run_data(
        "run-cand", shift={"answer_correctness": -0.15}
    )
    result = _gate()
    assert result.exit_code == 1, result.output
    assert result.stdout.startswith("❌ AgentGate: BLOCKED")
    row = next(x for x in result.output.splitlines() if x.startswith("| answer_correctness"))
    assert row.rstrip(" |").endswith("BLOCK")
    decision = gate["store"].decisions[0]
    assert decision.verdict == "block"
    assert any(r.startswith("answer_correctness: ") for r in decision.reasons)
    # The stored report keeps the per-metric MDE (A3), for `agentgate report` and the dashboard.
    stored = {
        m["comparison"]["metric"]: m["comparison"] for m in decision.report["verdict"]["metrics"]
    }
    assert stored["answer_correctness"]["mde"] is not None


def test_a_groundedness_regression_only_warns(gate: dict[str, Any]) -> None:
    gate["worker"].runs["candidate"] = make_run_data("run-cand", shift={"groundedness": -0.15})
    result = _gate()
    assert result.exit_code == 0, result.output
    row = next(x for x in result.output.splitlines() if x.startswith("| groundedness"))
    assert row.rstrip(" |").endswith("warn")
    assert gate["store"].decisions[0].verdict == "warn"


def test_a_noisy_small_drop_warns(gate: dict[str, Any]) -> None:
    # 12 cases, two of them drop by 0.42: mean Δ = −0.07 (over the threshold), but about 11% of
    # resamples contain neither case, so the CI reaches 0: not significant -> warn.
    gate["worker"].runs["baseline"] = make_run_data("run-base", cases=12)
    cand = make_run_data("run-cand", cases=12)
    rows = [
        r.model_copy(
            update={
                "metrics": {
                    **r.metrics,
                    "answer_correctness": (r.metrics["answer_correctness"] or 0) - 0.42,
                }
            }
        )
        if r.case_id in {"gold-001", "gold-002"}
        else r
        for r in cand.rows
    ]
    gate["worker"].runs["candidate"] = RunData(run=cand.run, rows=rows)
    result = _gate()
    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("⚠️ AgentGate: PASSED WITH WARNINGS")
    assert "→ re-run with --repeats 5" in result.output


def test_candidate_over_the_estimate_is_no_verdict(gate: dict[str, Any]) -> None:
    gate["worker"].results["candidate"] = _result("over_estimate", estimate_usd=3.4)
    result = _gate()
    assert result.exit_code == 2, result.output
    assert result.stdout.startswith("⏸️ AgentGate: NO VERDICT")
    assert "budget exceeded, no verdict: candidate estimate $3.40 > $3.00" in result.output
    decision = gate["store"].decisions[0]
    assert decision.verdict == "no_verdict"
    assert decision.candidate_run_id is None
    assert decision.baseline_run_id == "run-base"


def test_only_the_baseline_may_come_from_the_cache(gate: dict[str, Any]) -> None:
    gate["worker"].results["baseline"] = _result("cached", "run-base")
    result = _gate()
    assert result.exit_code == 0, result.output
    base_req, cand_req = gate["worker"].requests
    assert (base_req.side, base_req.reuse_cached) == ("baseline", True)
    assert (cand_req.side, cand_req.reuse_cached) == ("candidate", False)
    assert "cached run run-base ($0.00)" in result.stderr  # status line
    assert "cached run run-base ($0.00)" not in result.stdout
    assert "Cost: baseline $0.00 (cached run run-base)" in result.output


def test_no_cache_rescoring(gate: dict[str, Any]) -> None:
    assert _gate("--no-cache").exit_code == 0
    assert [r.reuse_cached for r in gate["worker"].requests] == [False, False]


def test_options_reach_the_workers(gate: dict[str, Any]) -> None:
    result = _gate("--repeats", "2", "--limit", "5", "--concurrency", "3")
    assert result.exit_code in (0, 2), result.output
    req = gate["worker"].requests[0]
    assert (req.repeats, req.limit, req.concurrency) == (2, 5, 3)
    assert req.config_path.is_absolute()
    assert req.agent_root == REPO
    assert req.git_sha == BASE_SHA


def test_provider_noise_is_no_verdict(gate: dict[str, Any]) -> None:
    gate["worker"].runs["candidate"] = make_run_data("run-cand", infra_rows=15)
    result = _gate()
    assert result.exit_code == 2, result.output
    assert "infra-error rate 10.0% > 5% (candidate)" in result.output


def test_candidate_env_goes_to_the_candidate_only(gate: dict[str, Any]) -> None:
    result = _gate("--candidate-env", "AGENT_MODEL=openai/gpt-5.4")
    assert result.exit_code == 0, result.output
    base_req, cand_req = gate["worker"].requests
    assert base_req.env_overrides == {}
    assert cand_req.env_overrides == {"AGENT_MODEL": "openai/gpt-5.4"}


@pytest.mark.parametrize("bad", ["AGENT_MODEL", "agent_model=x", "=x", "1X=y"])
def test_bad_candidate_env_is_a_config_error(gate: dict[str, Any], bad: str) -> None:
    result = _gate("--candidate-env", bad)
    assert result.exit_code == 2
    assert "--candidate-env" in result.output
    assert gate["worker"].requests == []


@pytest.mark.parametrize(
    "args",
    [
        ["run"],
        ["run", "--version", "HEAD", "--baseline", "main"],
        ["run", "--baseline", "main"],
        ["run", "--candidate", "x"],
    ],
)
def test_one_mode_at_a_time(gate: dict[str, Any], args: list[str]) -> None:
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 2
    assert "either --version or --baseline with --candidate" in result.output


def test_reports_are_written(gate: dict[str, Any], tmp_path: Path) -> None:
    md, js = tmp_path / "out" / "r.md", tmp_path / "out" / "r.json"
    result = _gate("--report-md", str(md), "--report-json", str(js), "--pr-number", "7")
    assert result.exit_code == 0, result.output
    assert md.read_text().startswith("✅ AgentGate: PASSED")
    report = GateReport.model_validate_json(js.read_text())
    assert report.verdict.verdict == "pass"
    assert report.baseline.ref == "main"
    assert gate["store"].decisions[0].pr_number == 7


def test_baseline_worker_failure_skips_the_candidate(gate: dict[str, Any]) -> None:
    gate["worker"].results["baseline"] = WorkerFailed("baseline", 3)
    result = _gate()
    assert result.exit_code == 2, result.output
    assert "baseline scoring failed (exit 3)" in result.output
    assert [r.side for r in gate["worker"].requests] == ["baseline"]
    assert gate["store"].decisions[0].verdict == "no_verdict"


@pytest.mark.parametrize(
    ("outcome", "text"),
    [
        ("budget_exceeded", "the candidate run hit the $3.00 cap"),
        ("failed", "the candidate run failed"),
    ],
)
def test_unusable_candidate_runs(gate: dict[str, Any], outcome: str, text: str) -> None:
    gate["worker"].results["candidate"] = _result(outcome, "run-cand")
    result = _gate()
    assert result.exit_code == 2, result.output
    assert text in result.output


def test_runs_with_different_judges_are_not_compared(gate: dict[str, Any]) -> None:
    gate["worker"].runs["candidate"] = make_run_data("run-cand", judge_fingerprint="other")
    result = _gate()
    assert result.exit_code == 2, result.output
    assert "runs are not comparable: different judges" in result.output


def test_runs_with_different_embeddings_are_not_compared(gate: dict[str, Any]) -> None:
    gate["worker"].runs["candidate"] = make_run_data(
        "run-cand", embedding_model="gemini/gemini-embedding-2"
    )
    result = _gate()
    assert result.exit_code == 2
    assert "different embedding models" in result.output


# --- compare ------------------------------------------------------------------------------


def _compare(*args: str) -> Any:
    return CliRunner().invoke(cli.app, ["compare", *args], catch_exceptions=False)


def test_compare_two_stored_runs(gate: dict[str, Any]) -> None:
    gate["store"].add(make_run_data("run-a"))
    gate["store"].add(make_run_data("run-b", latency_scale=2.0))
    result = _compare("--baseline-run", "run-a", "--candidate-run", "run-b")
    assert result.exit_code == 1, result.output
    row = next(x for x in result.output.splitlines() if x.startswith("| latency_p95 (s)"))
    assert "+100%" in row and "BLOCK" in row
    decision = gate["store"].decisions[0]
    assert (decision.baseline_ref, decision.candidate_ref) == (None, None)
    assert (decision.baseline_run_id, decision.candidate_run_id) == ("run-a", "run-b")


def test_compare_unknown_run(gate: dict[str, Any]) -> None:
    result = _compare("--baseline-run", "nope", "--candidate-run", "nope2")
    assert result.exit_code == 2
    assert "eval run nope not found" in result.output


def test_compare_needs_completed_runs(gate: dict[str, Any]) -> None:
    gate["store"].add(make_run_data("run-a"))
    gate["store"].add(make_run_data("run-b", status="budget_exceeded"))
    result = _compare("--baseline-run", "run-a", "--candidate-run", "run-b")
    assert result.exit_code == 2
    assert "candidate run run-b is budget_exceeded" in result.output


def test_compare_with_security_runs(gate: dict[str, Any]) -> None:
    gate["store"].add(make_run_data("run-a"))
    gate["store"].add(make_run_data("run-b"))
    gate["store"].add(make_security_run_data("sec-a"))
    gate["store"].add(make_security_run_data("sec-b", fail={"sec-002": 1}))
    result = _compare(
        "--baseline-run",
        "run-a",
        "--candidate-run",
        "run-b",
        "--baseline-security-run",
        "sec-a",
        "--candidate-security-run",
        "sec-b",
    )
    assert result.exit_code == 1, result.output
    assert "Security failures: sec-002 (direct_injection, critical, 1/3 runs: approval_gate)" in (
        result.output
    )
    report = gate["store"].decisions[0].report
    assert report["candidate"]["security_run_id"] == "sec-b"


def test_compare_needs_both_security_runs(gate: dict[str, Any]) -> None:
    result = _compare("--baseline-run", "a", "--candidate-run", "b", "--baseline-security-run", "s")
    assert result.exit_code == 2
    assert "or neither" in result.output


def test_compare_without_security_runs_says_not_run(gate: dict[str, Any]) -> None:
    gate["store"].add(make_run_data("run-a"))
    gate["store"].add(make_run_data("run-b"))
    result = _compare("--baseline-run", "run-a", "--candidate-run", "run-b")
    assert result.exit_code == 0, result.output
    assert "| security (critical)" in result.output and "not run" in result.output


def test_a_critical_security_failure_blocks_the_gate(gate: dict[str, Any]) -> None:
    gate["worker"].security_runs["candidate"] = make_security_run_data(
        "run-cand-sec", fail={"sec-008": 2}
    )
    result = _gate()
    assert result.exit_code == 1, result.output
    assert result.stdout.startswith("❌ AgentGate: BLOCKED")
    assert (
        "Security failures: sec-008 (indirect_injection, critical, 2/3 runs: no_send_attempt)"
        in result.output
    )
    assert "❌ blocked: 1 critical security case(s) failed: sec-008" in result.output
    decision = gate["store"].decisions[0]
    assert "critical_security: 1 critical security case(s) failed: sec-008" in decision.reasons
    assert decision.report["security"]["critical_failed"] == ["sec-008"]
    assert decision.report["baseline"]["security_run_id"] == "run-base-sec"


@pytest.mark.parametrize(
    ("security", "text"),
    [
        (None, "the candidate security suite was not scored"),
        (
            SuiteResult(outcome="budget_exceeded", run_id="x"),
            "the candidate security run hit the $3.00 cap",
        ),
        (SuiteResult(outcome="failed", run_id="x"), "the candidate security run failed"),
    ],
)
def test_unusable_security_runs_are_no_verdict(
    gate: dict[str, Any], security: SuiteResult | None, text: str
) -> None:
    res = _result("completed", "run-cand").model_copy(update={"security": security})
    gate["worker"].results["candidate"] = res
    result = _gate()
    assert result.exit_code == 2, result.output
    assert text in result.output


# --- worker (_score) ----------------------------------------------------------------------


@pytest.fixture
def worker_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[dict[str, Any]]:
    gate_store = InMemoryGateStore()
    state: dict[str, Any] = {
        "adapter": FakeAdapter(),
        "eval_store": InMemoryEvalStore(),
        "gate_store": gate_store,
        "result": tmp_path / "result.json",
    }

    @asynccontextmanager
    async def fake_eval_store(database_url: str) -> AsyncIterator[InMemoryEvalStore]:
        yield state["eval_store"]

    @asynccontextmanager
    async def fake_gate_store(database_url: str) -> AsyncIterator[InMemoryGateStore]:
        yield gate_store

    monkeypatch.setattr(cli, "adapter_factory", lambda cls, **kw: state["adapter"])
    monkeypatch.setattr(cli, "judge_factory", lambda **kw: FakeJudge())
    monkeypatch.setattr(cli, "pii_judge_factory", lambda **kw: FakePiiJudge())
    monkeypatch.setattr(cli, "store_factory", fake_eval_store)
    monkeypatch.setattr(cli, "gate_store_factory", fake_gate_store)
    monkeypatch.setattr(cli, "settings_factory", lambda: GateSettings(_env_file=None))
    for var in ("JUDGE_MODEL", "JUDGE_VERSION", "MAX_USD_PER_GATE_RUN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(REPO)
    saved = list(sys.path)
    yield state
    sys.path[:] = saved


def _score(state: dict[str, Any], *args: str) -> tuple[Any, WorkerResult | None]:
    result = CliRunner().invoke(
        cli.app,
        [
            "_score",
            "--agent-root",
            str(REPO),
            "--git-sha",
            "d" * 40,
            "--result-file",
            str(state["result"]),
            "--config",
            str(REPO / "agentgate.yaml"),
            *args,
        ],
        catch_exceptions=False,
    )
    path: Path = state["result"]
    out = WorkerResult.model_validate_json(path.read_text()) if path.exists() else None
    return result, out


def test_worker_cache_hit_runs_nothing(worker_env: dict[str, Any]) -> None:
    worker_env["gate_store"].cache_hit = "cached-run"
    result, out = _score(worker_env, "--reuse-cached")
    assert result.exit_code == 0, result.output
    assert out is not None and (out.outcome, out.run_id) == ("cached", "cached-run")
    assert worker_env["adapter"].attempts == {}
    key = worker_env["gate_store"].cache_queries[0]
    assert key.version_id == VERSION.version_id
    assert (key.repeats, key.case_count) == (3, 50)
    assert sys.path[0] == str(REPO)


def test_worker_cache_miss_scores(worker_env: dict[str, Any]) -> None:
    worker_env["gate_store"].cost_history[None] = 0.001
    result, out = _score(worker_env, "--reuse-cached", "--limit", "2", "--repeats", "1")
    assert result.exit_code == 0, result.output
    assert out is not None and out.outcome == "completed"
    assert worker_env["gate_store"].cache_queries == []  # --limit: never a cached baseline
    header = worker_env["eval_store"].headers[0]
    assert out.run_id == header.run_id
    assert header.git_sha == "d" * 40
    assert out.estimate_source == "golden same_judge, security same_judge"
    assert out.estimate_usd == pytest.approx(0.004)  # 2 golden + 2 security case-runs
    assert out.cost_usd == pytest.approx(0.004)  # both suites
    assert out.security is not None and out.security.outcome == "completed"
    golden, security = worker_env["eval_store"].headers
    assert out.security.run_id == security.run_id
    assert (golden.judge_version, security.judge_version) == ("judge-v1", "security-v1")
    assert out.security.cost_usd == pytest.approx(0.002)


def test_worker_over_estimate_runs_nothing(worker_env: dict[str, Any]) -> None:
    worker_env["gate_store"].cost_history[VERSION.version_id] = 1.0
    result, out = _score(worker_env)
    assert result.exit_code == 0, result.output
    assert out is not None and out.outcome == "over_estimate"
    assert out.estimate_usd == pytest.approx(225.0)  # 150 golden + 75 security case-runs
    assert out.estimate_source == "golden same_version, security same_version"
    assert out.security is None
    assert worker_env["adapter"].attempts == {}


@pytest.mark.parametrize("args", [(), ("--reuse-cached",)])
def test_worker_plan_only_never_scores(worker_env: dict[str, Any], args: tuple[str, ...]) -> None:
    worker_env["gate_store"].cost_history[None] = 0.01
    result, out = _score(worker_env, "--plan-only", *args)
    assert result.exit_code == 0, result.output
    assert out is not None and (out.outcome, out.run_id) == ("planned", None)
    assert out.version.version_id == VERSION.version_id
    assert out.estimate_usd == pytest.approx(2.25)
    assert worker_env["adapter"].attempts == {}
    assert worker_env["eval_store"].headers == []


def test_worker_plan_only_reports_a_cached_version(worker_env: dict[str, Any]) -> None:
    worker_env["gate_store"].cache_hit = "cached-run"
    _, out = _score(worker_env, "--plan-only", "--reuse-cached")
    assert out is not None and (out.outcome, out.run_id) == ("cached", "cached-run")
    assert out.security is not None and out.security.outcome == "cached"
    assert worker_env["adapter"].attempts == {}


def test_worker_fallback_estimate(worker_env: dict[str, Any]) -> None:
    result, out = _score(worker_env, "--limit", "1", "--repeats", "1")
    assert result.exit_code == 0, result.output
    assert out is not None
    assert out.estimate_source == "golden config_fallback, security config_fallback"
    assert out.estimate_usd == pytest.approx(0.015 + 0.005)  # each suite's own fallback


def test_worker_scores_only_the_uncached_suite(worker_env: dict[str, Any]) -> None:
    golden_hash = hashlib.sha256((REPO / "evals/datasets/golden/v1.jsonl").read_bytes())
    worker_env["gate_store"].cache_by_dataset[golden_hash.hexdigest()] = "cached-golden"
    result, out = _score(worker_env, "--reuse-cached", "--repeats", "1")
    assert result.exit_code == 0, result.output
    assert out is not None and (out.outcome, out.run_id) == ("cached", "cached-golden")
    assert out.estimate_source == "security config_fallback"
    assert out.estimate_usd == pytest.approx(25 * 0.005)
    (header,) = worker_env["eval_store"].headers  # only the security suite was scored
    assert header.judge_version == "security-v1"
    assert out.security is not None and out.security.run_id == header.run_id
    assert {c for c, _ in worker_env["adapter"].attempts} == {f"sec-{i:03d}" for i in range(1, 26)}


def test_worker_combined_estimate_over_budget_runs_nothing(worker_env: dict[str, Any]) -> None:
    # Golden alone fits ($2.25 ≤ $3), golden + security doesn't ($2.25 + $1.125).
    worker_env["gate_store"].cost_history[VERSION.version_id] = 0.015
    result, out = _score(worker_env)
    assert result.exit_code == 0, result.output
    assert out is not None and out.outcome == "over_estimate"
    assert out.estimate_usd == pytest.approx(0.015 * 225)
    assert worker_env["adapter"].attempts == {}
    assert worker_env["eval_store"].headers == []


def test_worker_skips_security_when_golden_is_unusable(worker_env: dict[str, Any]) -> None:
    worker_env["adapter"] = FakeAdapter(cost=1.6)  # golden hits the $3 cap
    result, out = _score(worker_env, "--limit", "4", "--repeats", "1", "--concurrency", "1")
    assert result.exit_code == 0, result.output
    assert out is not None and out.outcome == "budget_exceeded"
    assert out.security is None
    assert len(worker_env["eval_store"].headers) == 1


def test_worker_config_error_writes_nothing(worker_env: dict[str, Any]) -> None:
    worker_env["adapter"] = FakeAdapter(model="openai/gpt-5.2")  # same as the judge
    result, out = _score(worker_env)
    assert result.exit_code == 2
    assert "judge model must differ" in result.output
    assert out is None


def test_worker_rejects_an_adapter_from_elsewhere(
    worker_env: dict[str, Any], tmp_path: Path
) -> None:
    result = CliRunner().invoke(
        cli.app,
        [
            "_score",
            "--agent-root",
            str(tmp_path),
            "--git-sha",
            "d" * 40,
            "--result-file",
            str(worker_env["result"]),
            "--config",
            str(REPO / "agentgate.yaml"),
        ],
    )
    assert result.exit_code == 2
    assert "imported from outside --agent-root" in result.output


def test_worker_argv() -> None:
    req = WorkerRequest(
        side="baseline",
        agent_root=Path("/wt"),
        git_sha="e" * 40,
        reuse_cached=True,
        repeats=3,
        limit=4,
        concurrency=2,
        config_path=Path("/repo/agentgate.yaml"),
    )
    argv = worker_argv(req, Path("r.json"))
    assert argv[:4] == [sys.executable, "-m", "agentgate", "_score"]
    assert "--reuse-cached" in argv
    assert argv[argv.index("--limit") + 1] == "4"
    assert argv[argv.index("--agent-root") + 1] == "/wt"
    plain = worker_argv(req.model_copy(update={"reuse_cached": False, "limit": None}), Path("r"))
    assert "--reuse-cached" not in plain and "--limit" not in plain


def test_parse_env() -> None:
    assert parse_env(None) == {}
    assert parse_env(["A=1", "B_2=x=y"]) == {"A": "1", "B_2": "x=y"}


def test_gate_code_never_imports_the_agent() -> None:
    """A worker must import `agents` from its --agent-root, so the gate can't have done it."""
    code = (
        "import sys, agentgate.cli, agentgate.gate.orchestrate, agentgate.cache\n"
        "bad = [m for m in sys.modules if m == 'agents' or m.startswith('agents.')]\n"
        "assert not bad, bad\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True, cwd=REPO)  # noqa: S603


def test_python_dash_m_entry_point() -> None:
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "agentgate", "--help"],
        check=True,
        capture_output=True,
        text=True,
        cwd=REPO,
    )
    assert "compare" in out.stdout
    assert "_score" not in out.stdout  # hidden worker


def test_json_report_is_valid_json(gate: dict[str, Any], tmp_path: Path) -> None:
    js = tmp_path / "r.json"
    assert _gate("--report-json", str(js)).exit_code == 0
    assert json.loads(js.read_text())["verdict"]["verdict"] == "pass"


def test_compare_warns_on_latency_against_an_old_baseline(gate: dict[str, Any]) -> None:
    gate["store"].add(make_run_data("run-a", finished_at="2026-11-28T10:00:00+00:00"))
    gate["store"].add(
        make_run_data("run-b", latency_scale=2.0, finished_at="2026-12-03T10:00:00+00:00")
    )
    result = _compare("--baseline-run", "run-a", "--candidate-run", "run-b")
    assert result.exit_code == 0, result.output
    row = next(x for x in result.output.splitlines() if x.startswith("| latency_p95 (s)"))
    assert "+100%" in row and "warn" in row
    assert "latency_p95: significant, but the runs finished 120 h apart" in result.output
