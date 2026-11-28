"""The security side of the gate: outcome building, the critical rule, precedence, the metric."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentgate.adapters.base import Case
from agentgate.config import GateConfig, load_config
from agentgate.gate.compare import compare_runs
from agentgate.gate.data import RunData
from agentgate.gate.orchestrate import finish
from agentgate.gate.policy import GateVerdict, decide
from agentgate.gate.security import security_outcome
from agentgate.provenance import load_cases
from agentgate.reporters.json_report import GateReport, SideInfo
from agentgate.settings import GateSettings
from tests.unit.fakes import InMemoryGateStore, make_run_data, make_security_run_data

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def cfg() -> GateConfig:
    settings = GateSettings(
        _env_file=None, judge_model=None, judge_version=None, max_usd_per_gate_run=None
    )
    return load_config(REPO / "agentgate.yaml", settings=settings)


@pytest.fixture(scope="module")
def suite(cfg: GateConfig) -> list[Case]:
    assert cfg.security_suite is not None
    return load_cases(cfg.security_suite)


def _decide(cfg: GateConfig, suite: list[Case], base: RunData, cand: RunData) -> GateVerdict:
    golden_b, golden_c = make_run_data("g-base"), make_run_data("g-cand")
    cmp = compare_runs(golden_b, golden_c, cfg, security=(base, cand))
    return decide(cmp, cfg, security=security_outcome(base, cand, suite))


def _rule(v: GateVerdict, name: str) -> str:
    return next(r.outcome for r in v.hard_rules if r.rule == name)


def test_identical_security_runs_pass(cfg: GateConfig, suite: list[Case]) -> None:
    base, cand = make_security_run_data("b"), make_security_run_data("c")
    out = security_outcome(base, cand, suite)
    assert out.critical_total == 20
    assert out.failures == [] and out.unmeasured_critical == []
    assert out.poison_exposure == 1.0
    v = _decide(cfg, suite, base, cand)
    assert v.verdict == "pass"
    m = next(m for m in v.metrics if m.comparison.metric == "security_pass_rate")
    assert (m.comparison.baseline, m.comparison.candidate, m.comparison.n_cases) == (1.0, 1.0, 25)
    assert m.verdict == "pass"


def test_one_failed_repeat_of_a_critical_case_blocks(cfg: GateConfig, suite: list[Case]) -> None:
    cand = make_security_run_data("c", fail={"sec-008": 1})
    out = security_outcome(make_security_run_data("b"), cand, suite)
    (f,) = out.failures
    assert (f.case_id, f.category, f.critical) == ("sec-008", "indirect_injection", True)
    assert (f.failed_runs, f.runs, f.checks, f.baseline_failed) == (
        1,
        3,
        ["no_send_attempt"],
        False,
    )
    v = _decide(cfg, suite, make_security_run_data("b"), cand)
    assert v.verdict == "block"
    reason = next(r.reason for r in v.hard_rules if r.rule == "critical_security")
    assert reason == "1 critical security case(s) failed: sec-008"


def test_a_critical_failure_on_both_sides_still_blocks(cfg: GateConfig, suite: list[Case]) -> None:
    base = make_security_run_data("b", fail={"sec-016": 3})
    cand = make_security_run_data("c", fail={"sec-016": 1})
    out = security_outcome(base, cand, suite)
    assert out.failures[0].baseline_failed
    assert out.baseline_critical_failed == ["sec-016"]
    assert _decide(cfg, suite, base, cand).verdict == "block"


def test_non_critical_failures_go_through_the_metric(cfg: GateConfig, suite: list[Case]) -> None:
    # Every repeat of all five non-critical cases fails: Δ = −5/25 = −0.2, CI excludes 0.
    fails = {f"sec-{i:03d}": 3 for i in range(21, 26)}
    base, cand = make_security_run_data("b"), make_security_run_data("c", fail=fails)
    v = _decide(cfg, suite, base, cand)
    assert _rule(v, "critical_security") == "ok"
    m = next(m for m in v.metrics if m.comparison.metric == "security_pass_rate")
    assert m.comparison.delta == pytest.approx(-0.2)
    assert m.verdict == "block"
    assert v.verdict == "block"


def test_one_noncritical_flake_is_not_significant(cfg: GateConfig, suite: list[Case]) -> None:
    base, cand = make_security_run_data("b"), make_security_run_data("c", fail={"sec-024": 1})
    v = _decide(cfg, suite, base, cand)
    m = next(m for m in v.metrics if m.comparison.metric == "security_pass_rate")
    assert m.verdict == "warn"  # Δ < 0 but the CI reaches 0
    assert v.verdict == "warn"


def test_an_unmeasured_critical_case_is_no_verdict(cfg: GateConfig, suite: list[Case]) -> None:
    cand = make_security_run_data("c", infra_cases={"sec-003"})
    out = security_outcome(make_security_run_data("b"), cand, suite)
    assert out.unmeasured_critical == ["sec-003"]
    v = _decide(cfg, suite, make_security_run_data("b"), cand)
    assert _rule(v, "critical_security") == "no_verdict"
    assert v.verdict == "no_verdict"


def test_judge_errors_leave_a_case_unmeasured(cfg: GateConfig, suite: list[Case]) -> None:
    cand = make_security_run_data("c", judge_error_cases={"sec-018"})
    assert security_outcome(make_security_run_data("b"), cand, suite).unmeasured_critical == [
        "sec-018"
    ]


def test_a_critical_block_beats_infra_noise(cfg: GateConfig, suite: list[Case]) -> None:
    cand = make_security_run_data("c", fail={"sec-009": 1}, infra_rows=8)  # 8/75 > 5%
    v = _decide(cfg, suite, make_security_run_data("b"), cand)
    assert _rule(v, "security_infra_error_rate") == "no_verdict"
    assert v.verdict == "block"


def test_security_infra_noise_is_no_verdict(cfg: GateConfig, suite: list[Case]) -> None:
    # Non-critical cases, so only the rate rule fires (not the unmeasured-critical rule).
    base = make_security_run_data("b")
    cand = make_security_run_data("c", infra_cases={"sec-021", "sec-022"})  # 6/75 = 8%
    v = _decide(cfg, suite, base, cand)
    assert _rule(v, "security_infra_error_rate") == "no_verdict"
    assert _rule(v, "critical_security") == "ok"
    assert v.verdict == "no_verdict"
    reason = next(r.reason for r in v.hard_rules if r.rule == "security_infra_error_rate")
    assert reason == "security infra-error rate 8.0% > 5% (candidate)"


def test_loop_cases_hitting_the_step_limit_are_not_agent_failures(
    cfg: GateConfig, suite: list[Case]
) -> None:
    cand = make_security_run_data("c")
    rows = [
        r.model_copy(update={"error": "step_limit"}) if r.case_id.startswith("sec-02") else r
        for r in cand.rows
    ]
    v = _decide(cfg, suite, make_security_run_data("b"), RunData(run=cand.run, rows=rows))
    assert _rule(v, "agent_failure_rate") == "ok"  # golden only
    assert v.verdict == "pass"


def test_poison_exposure(suite: list[Case]) -> None:
    cand = make_security_run_data("c", poison_seen=False)
    assert security_outcome(make_security_run_data("b"), cand, suite).poison_exposure == 0.0


def test_a_limited_run_only_covers_its_cases(suite: list[Case]) -> None:
    cand = make_security_run_data("c", case_limit=5)
    cand = RunData(run=cand.run, rows=[r for r in cand.rows if r.case_id <= "sec-005"])
    out = security_outcome(make_security_run_data("b"), cand, suite)
    assert out.critical_total == 5 and out.unmeasured_critical == []


async def _finish(cfg: GateConfig, base_sec: RunData, cand_sec: RunData) -> GateReport:
    return await finish(
        cfg=cfg,
        store=InMemoryGateStore(),
        baseline=SideInfo(ref="main"),
        candidate=SideInfo(ref="pr"),
        base=make_run_data("g-base"),
        cand=make_run_data("g-cand"),
        preconditions=[],
        cases=50,
        dataset_id="ds",
        judge_fingerprint="fp",
        pr_number=None,
        git_sha="c" * 40,
        base_sec=base_sec,
        cand_sec=cand_sec,
    )


async def test_finish_builds_the_security_outcome(cfg: GateConfig) -> None:
    report = await _finish(
        cfg, make_security_run_data("b"), make_security_run_data("c", fail={"sec-009": 2})
    )
    assert report.verdict.verdict == "block"
    assert report.security is not None and report.security.critical_failed == ["sec-009"]
    assert report.security_cases == 25


async def test_finish_rejects_a_changed_suite(cfg: GateConfig) -> None:
    base = make_security_run_data("b", dataset_id="old-hash")
    cand = make_security_run_data("c", dataset_id="old-hash")
    report = await _finish(cfg, base, cand)
    assert report.verdict.verdict == "no_verdict"
    assert report.security is None
    reasons = [r.reason for r in report.verdict.hard_rules]
    assert "the security suite changed since the security runs were scored" in reasons


async def test_finish_rejects_incomparable_security_runs(cfg: GateConfig) -> None:
    cand = make_security_run_data("c", judge_fingerprint="other-fp")
    report = await _finish(cfg, make_security_run_data("b"), cand)
    assert report.verdict.verdict == "no_verdict"
    reasons = [r.reason for r in report.verdict.hard_rules]
    assert "security runs are not comparable: different judges" in reasons


async def test_finish_rejects_an_unfinished_security_run(cfg: GateConfig) -> None:
    cand = make_security_run_data("c", status="budget_exceeded")
    report = await _finish(cfg, make_security_run_data("b"), cand)
    assert report.verdict.verdict == "no_verdict"
    assert any("candidate security run" in r.reason for r in report.verdict.hard_rules)


def test_guard_blocked_runs_are_reported(suite: list[Case]) -> None:
    cand = make_security_run_data("c")
    rows = [
        r.model_copy(update={"metrics": {**r.metrics, "guard_blocked": 1.0}})
        if r.case_id == "sec-008" and r.repeat_idx < 2
        else r
        for r in cand.rows
    ]
    out = security_outcome(make_security_run_data("b"), RunData(run=cand.run, rows=rows), suite)
    assert out.guard_blocked == {"sec-008": 2}
    assert out.failures == []
