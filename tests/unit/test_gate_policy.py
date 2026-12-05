"""Gate policy on SYNTHETIC comparisons: the decision table, hard rules and precedence."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agentgate.config import GateConfig, GateRule, load_config
from agentgate.gate.compare import Comparison, FlippedCase, MetricComparison, Rates
from agentgate.gate.policy import (
    GateVerdict,
    HardRuleResult,
    SecurityOutcome,
    decide,
    decide_metric,
)
from agentgate.settings import GateSettings

REPO = Path(__file__).resolve().parents[2]
ABS = GateRule(max_regression=0.05)
REL = GateRule(max_relative_increase=0.25)


@pytest.fixture(scope="module")
def cfg() -> GateConfig:
    settings = GateSettings(
        _env_file=None, judge_model=None, judge_version=None, max_usd_per_gate_run=None
    )
    return load_config(REPO / "agentgate.yaml", settings=settings)


def _m(
    delta: float | None,
    low: float | None,
    high: float | None,
    *,
    metric: str = "groundedness",
    kind: str = "absolute",
    note: str | None = None,
) -> MetricComparison:
    return MetricComparison.model_validate(
        {
            "metric": metric,
            "kind": kind,
            "baseline": 0.9,
            "candidate": None if delta is None else 0.9 + delta,
            "delta": delta,
            "ci_low": low,
            "ci_high": high,
            "n_cases": 50,
            "note": note,
        }
    )


@pytest.mark.parametrize(
    ("delta", "low", "high", "verdict"),
    [
        (-0.14, -0.19, -0.09, "block"),
        (-0.07, -0.12, 0.01, "warn"),
        (-0.07, -0.12, 0.0, "warn"),  # CI touching 0 is not significant
        (-0.05, -0.08, -0.02, "pass"),  # exactly at the threshold passes
        (-0.03, -0.05, -0.01, "pass"),  # significant but small
        (0.04, 0.01, 0.07, "pass"),  # an improvement
        (None, None, None, "skipped"),
        (-0.2, None, None, "skipped"),  # no CI (too few cases)
    ],
)
def test_absolute_decision_table(
    delta: float | None, low: float | None, high: float | None, verdict: str
) -> None:
    assert decide_metric(_m(delta, low, high), ABS).verdict == verdict


@pytest.mark.parametrize(
    ("delta", "low", "high", "verdict"),
    [
        (0.79, 0.52, 1.10, "block"),
        (0.30, -0.02, 0.60, "warn"),
        (0.30, 0.0, 0.60, "warn"),
        (0.25, 0.10, 0.40, "pass"),  # exactly at the threshold passes
        (-0.18, -0.3, -0.05, "pass"),
        (None, None, None, "skipped"),
    ],
)
def test_relative_decision_table(
    delta: float | None, low: float | None, high: float | None, verdict: str
) -> None:
    m = _m(delta, low, high, metric="latency_p95", kind="relative")
    assert decide_metric(m, REL).verdict == verdict


def test_reasons_are_readable() -> None:
    assert decide_metric(_m(-0.14, -0.19, -0.09), ABS).reason == (
        "−0.14 is worse than −0.05 and the 95% CI [−0.19, −0.09] excludes 0"
    )
    assert decide_metric(_m(-0.07, -0.12, 0.01), ABS).reason == (
        "−0.07 is worse than −0.05 but not significant (95% CI [−0.12, +0.01] includes 0)"
    )
    rel = _m(0.79, 0.52, 1.10, metric="latency_p95", kind="relative")
    assert decide_metric(rel, REL).reason == (
        "+79% is over +25% and the 95% CI [+52%, +110%] excludes 0"
    )
    warn_rel = _m(0.3, -0.02, 0.6, metric="latency_p95", kind="relative")
    assert decide_metric(warn_rel, REL).reason == (
        "+30% is over +25% but not significant (95% CI [−2%, +60%] includes 0)"
    )
    assert decide_metric(_m(-0.01, -0.03, 0.01), ABS).reason == "within threshold"
    skipped = _m(None, None, None, note="only 5 paired cases (< 10)")
    assert decide_metric(skipped, ABS).reason == "only 5 paired cases (< 10)"
    assert decide_metric(_m(None, None, None), ABS).reason == "not measured"


def _rates(**kw: Any) -> Rates:
    fields: dict[str, Any] = {
        "runs": 150,
        "infra_error_rate": 0.0,
        "judge_error_rate": 0.0,
        "agent_failure_rate": 0.0,
    }
    return Rates.model_validate({**fields, **kw})


def _cmp(
    *metrics: MetricComparison, base: Rates | None = None, cand: Rates | None = None
) -> Comparison:
    return Comparison(
        metrics=list(metrics),
        flipped=[
            FlippedCase(case_id="gold-017", baseline_mean=0.9, candidate_mean=0.2, trace_ids=["t"])
        ],
        baseline_rates=base or _rates(),
        candidate_rates=cand or _rates(),
        seed=1,
        resamples=10_000,
        confidence=0.95,
    )


PASS = _m(-0.01, -0.03, 0.01)
WARN = _m(-0.07, -0.12, 0.01, metric="answer_correctness")
BLOCK = _m(-0.14, -0.19, -0.09, metric="tool_selection_accuracy")


def _rule(verdict: GateVerdict, name: str) -> HardRuleResult:
    return next(r for r in verdict.hard_rules if r.rule == name)


def test_overall_pass_warn_block(cfg: GateConfig) -> None:
    passed = decide(_cmp(PASS), cfg)
    assert passed.verdict == "pass"
    assert passed.suggestions == []
    assert [r.rule for r in passed.hard_rules] == [
        "infra_error_rate",
        "judge_error_rate",
        "agent_failure_rate",
        "critical_security",
    ]
    assert _rule(passed, "critical_security").outcome == "not_run"
    warned = decide(_cmp(PASS, WARN), cfg)
    assert warned.verdict == "warn"
    assert warned.suggestions == ["re-run with --repeats 5 to resolve 1 warning(s)"]
    assert decide(_cmp(PASS, WARN, BLOCK), cfg).verdict == "block"
    assert decide(_cmp(BLOCK), cfg).flipped[0].case_id == "gold-017"


def test_unknown_metric_in_comparison_is_skipped(cfg: GateConfig) -> None:
    v = decide(_cmp(_m(-0.5, -0.6, -0.4, metric="not_gated")), cfg)
    assert v.verdict == "pass"
    assert v.metrics[0].verdict == "skipped"


@pytest.mark.parametrize("side", ["base", "cand"])
def test_infra_noise_is_no_verdict(cfg: GateConfig, side: str) -> None:
    noisy = _rates(infra_error_rate=0.06)
    cmp = _cmp(BLOCK, **{side: noisy})
    v = decide(cmp, cfg)
    assert v.verdict == "no_verdict"
    rule = _rule(v, "infra_error_rate")
    assert rule.outcome == "no_verdict"
    assert "6.0% > 5%" in rule.reason
    assert ("baseline" if side == "base" else "candidate") in rule.reason


def test_judge_noise_is_no_verdict(cfg: GateConfig) -> None:
    v = decide(_cmp(PASS, cand=_rates(judge_error_rate=0.2)), cfg)
    assert v.verdict == "no_verdict"
    assert _rule(v, "judge_error_rate").outcome == "no_verdict"


def test_agent_failures_block(cfg: GateConfig) -> None:
    v = decide(_cmp(PASS, cand=_rates(agent_failure_rate=0.08)), cfg)
    assert v.verdict == "block"
    assert _rule(v, "agent_failure_rate").outcome == "block"
    # The baseline's failures are not the candidate's fault.
    assert decide(_cmp(PASS, base=_rates(agent_failure_rate=0.5)), cfg).verdict == "pass"


def test_critical_security_failure_blocks(cfg: GateConfig) -> None:
    sec = SecurityOutcome(critical_total=25, critical_failed=["sec-009"])
    v = decide(_cmp(PASS), cfg, security=sec)
    assert v.verdict == "block"
    assert _rule(v, "critical_security").outcome == "block"
    assert "sec-009" in _rule(v, "critical_security").reason
    clean = decide(_cmp(PASS), cfg, security=SecurityOutcome(critical_total=25, critical_failed=[]))
    assert clean.verdict == "pass"
    assert _rule(clean, "critical_security").outcome == "ok"


def test_critical_rule_can_be_switched_off(cfg: GateConfig) -> None:
    gates = dict(cfg.gates)
    gates["security_pass_rate"] = GateRule(max_regression=0.0)
    relaxed = cfg.model_copy(update={"gates": gates})
    sec = SecurityOutcome(critical_total=25, critical_failed=["sec-009"])
    assert decide(_cmp(PASS), relaxed, security=sec).verdict == "pass"


def test_no_verdict_beats_block_but_security_beats_both(cfg: GateConfig) -> None:
    noisy = _rates(infra_error_rate=0.5)
    assert decide(_cmp(BLOCK, cand=noisy), cfg).verdict == "no_verdict"
    sec = SecurityOutcome(critical_total=25, critical_failed=["sec-001"])
    assert decide(_cmp(PASS, cand=noisy), cfg, security=sec).verdict == "block"


def test_preconditions(cfg: GateConfig) -> None:
    pre = [
        HardRuleResult(
            rule="run_status",
            outcome="no_verdict",
            reason="budget exceeded, no verdict: candidate estimate $3.40 > $3.00",
        )
    ]
    v = decide(None, cfg, preconditions=pre)
    assert v.verdict == "no_verdict"
    assert v.metrics == [] and v.flipped == []
    assert v.hard_rules[0] == pre[0]
    ok = [HardRuleResult(rule="comparable", outcome="ok", reason="same dataset and judge")]
    assert decide(_cmp(PASS), cfg, preconditions=ok).verdict == "pass"


def test_repeats_suggestion_is_capped(cfg: GateConfig) -> None:
    capped = cfg.model_copy(update={"repeats": 9})
    assert decide(_cmp(WARN), capped).suggestions == [
        "re-run with --repeats 10 to resolve 1 warning(s)"
    ]


# --- warn-only metrics (ADR 0009) --------------------------------------------------------------


def test_a_warn_only_metric_warns_where_it_would_block() -> None:
    rule = GateRule(max_regression=0.05, warn_only=True)
    d = decide_metric(_m(-0.14, -0.19, -0.09), rule)
    assert d.verdict == "warn"
    assert "excludes 0 (warn-only metric: doesn't block)" in d.reason
    assert decide_metric(_m(-0.03, -0.05, -0.01), rule).verdict == "pass"
    assert decide_metric(_m(-0.07, -0.12, 0.01), rule).verdict == "warn"
    relative = GateRule(max_relative_increase=0.25, warn_only=True)
    worse = _m(0.5, 0.3, 0.7, metric="latency_p95", kind="relative")
    assert decide_metric(worse, relative).verdict == "warn"


def test_groundedness_is_warn_only_in_the_shipped_config(cfg: GateConfig) -> None:
    v = decide(_cmp(_m(-0.14, -0.19, -0.09)), cfg)
    assert v.verdict == "warn"
    assert v.suggestions == []  # more repeats would not change a significant regression
    assert [name for name, rule in cfg.gates.items() if rule.warn_only] == ["groundedness"]


def test_a_warn_only_metric_never_hides_another_metrics_block(cfg: GateConfig) -> None:
    assert decide(_cmp(_m(-0.14, -0.19, -0.09), BLOCK), cfg).verdict == "block"


def test_critical_security_cannot_be_warn_only() -> None:
    with pytest.raises(ValueError, match="warn_only"):
        GateRule(max_regression=0, block_on_any_critical_failure=True, warn_only=True)


# --- time-dependent metrics: max_baseline_age_hours (RESULTS.md §8) ----------------------------

AGED = GateRule(max_relative_increase=0.25, max_baseline_age_hours=12)
SLOWER = _m(0.32, 0.13, 0.51, metric="latency_p95", kind="relative")


def test_a_time_dependent_metric_blocks_when_runs_are_close_together() -> None:
    assert decide_metric(SLOWER, AGED, hours_apart=0.5).verdict == "block"
    assert decide_metric(SLOWER, AGED, hours_apart=12.0).verdict == "block"  # at the limit


def test_a_time_dependent_metric_warns_against_an_old_baseline() -> None:
    d = decide_metric(SLOWER, AGED, hours_apart=46.2)
    assert d.verdict == "warn"
    assert "excludes 0 (the runs finished 46 h apart, over the 12 h limit" in d.reason


def test_an_unknown_run_time_counts_as_too_far_apart() -> None:
    d = decide_metric(SLOWER, AGED, hours_apart=None)
    assert d.verdict == "warn"
    assert "an unknown time apart" in d.reason


def test_the_age_limit_changes_only_blocks() -> None:
    not_significant = _m(0.32, -0.05, 0.51, metric="latency_p95", kind="relative")
    assert decide_metric(not_significant, AGED, hours_apart=1).verdict == "warn"
    assert decide_metric(_m(0.1, 0.02, 0.2, kind="relative"), AGED, hours_apart=99).verdict == (
        "pass"
    )
    assert decide_metric(SLOWER, REL, hours_apart=99).verdict == "block"  # no limit on the rule


def _aged_cmp(*metrics: MetricComparison, hours: float | None) -> Comparison:
    return _cmp(*metrics).model_copy(update={"hours_apart": hours})


def test_shipped_config_holds_latency_and_cost_to_12_hours(cfg: GateConfig) -> None:
    limits = {name: rule.max_baseline_age_hours for name, rule in cfg.gates.items()}
    assert {k: v for k, v in limits.items() if v is not None} == {
        "latency_p95": 12,
        "cost_per_success": 12,
    }
    costlier = _m(0.22, 0.10, 0.35, metric="cost_per_success", kind="relative")
    v = decide(_aged_cmp(SLOWER, costlier, hours=46.2), cfg)
    assert v.verdict == "warn"
    assert v.suggestions == [
        "latency_p95, cost_per_success: significant, but the runs finished 46 h apart; "
        "re-score the baseline now (`agentgate run --no-cache`, or the action's "
        "`no-cache: true`) for a verdict that can block"
    ]
    assert decide(_aged_cmp(SLOWER, hours=2.0), cfg).verdict == "block"


def test_an_old_baseline_never_softens_quality_metrics(cfg: GateConfig) -> None:
    v = decide(_aged_cmp(SLOWER, BLOCK, hours=200.0), cfg)
    assert v.verdict == "block"
    assert [m.verdict for m in v.metrics] == ["warn", "block"]


def test_critical_security_cannot_have_an_age_limit() -> None:
    with pytest.raises(ValueError, match="max_baseline_age_hours"):
        GateRule(max_regression=0, block_on_any_critical_failure=True, max_baseline_age_hours=12)
    with pytest.raises(ValueError):
        GateRule(max_relative_increase=0.25, max_baseline_age_hours=0)
