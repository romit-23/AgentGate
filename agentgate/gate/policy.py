"""Gate policy (PRD 7.5): thresholds and hard rules turn a Comparison into a verdict.

Per metric (threshold t from agentgate.yaml, always a positive "allowed" amount):
- absolute (0-1 metrics): BLOCK if Δ < −t and the CI's upper bound is < 0; WARN if Δ < −t but
  the CI includes 0; otherwise pass.
- relative (latency_p95, cost_per_success): BLOCK if the change > +t and the CI's lower bound is
  > 0; WARN if the change > +t but the CI includes 0; otherwise pass.
- No CI (too few cases, or undefined): skipped. A skipped metric never blocks.
A change exactly at the threshold passes.

Hard rules: provider or judge noise above its limit on either side gives no verdict (neutral,
PRD 17), agent failures on the candidate above their limit block, and a critical security failure
blocks. Precedence: a critical security block > no verdict > block > warn > pass. A block computed
on broken data can't be trusted, but safety beats provider noise.

Pure functions: no I/O, no logging.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel

from agentgate.config import GateConfig, GateRule
from agentgate.gate.compare import Comparison, FlippedCase, MetricComparison, Rates

MetricVerdict = Literal["pass", "warn", "block", "skipped"]
Verdict = Literal["pass", "warn", "block", "no_verdict"]
RuleName = Literal[
    "run_status",
    "comparable",
    "infra_error_rate",
    "judge_error_rate",
    "agent_failure_rate",
    "critical_security",
]
RuleOutcome = Literal["ok", "block", "no_verdict", "not_run"]

EPS = 1e-12
MINUS = "−"  # PRD 7.5 prints a real minus sign
MAX_REPEATS = 10


class MetricDecision(BaseModel):
    comparison: MetricComparison
    verdict: MetricVerdict
    reason: str


class HardRuleResult(BaseModel):
    rule: RuleName
    outcome: RuleOutcome
    reason: str


class SecurityOutcome(BaseModel):
    """Critical security cases of the candidate (filled by the Milestone 5 security suite)."""

    critical_total: int
    critical_failed: list[str]


class GateVerdict(BaseModel):
    verdict: Verdict
    metrics: list[MetricDecision]
    hard_rules: list[HardRuleResult]
    flipped: list[FlippedCase]
    suggestions: list[str]


def signed(value: float, *, percent: bool = False) -> str:
    """`+0.02`, `−0.07`, `0.00`; with percent=True `+18%`, `−4%`, `0%`."""
    text = f"{abs(value) * 100:.0f}%" if percent else f"{abs(value):.2f}"
    if text.rstrip("%") in {"0", "0.00"}:
        return text
    return ("+" if value > 0 else MINUS) + text


def _ci(low: float, high: float, percent: bool) -> str:
    return f"[{signed(low, percent=percent)}, {signed(high, percent=percent)}]"


def decide_metric(c: MetricComparison, rule: GateRule) -> MetricDecision:
    if c.delta is None or c.ci_low is None or c.ci_high is None:
        return MetricDecision(comparison=c, verdict="skipped", reason=c.note or "not measured")
    relative = c.kind == "relative"
    if relative:
        t = rule.max_relative_increase
        crossed = t is not None and c.delta > t + EPS
        significant = c.ci_low > 0
        limit = f"+{(t or 0) * 100:.0f}%"
        word = "is over"
    else:
        t = rule.max_regression
        crossed = t is not None and c.delta < -t - EPS
        significant = c.ci_high < 0
        limit = f"{MINUS}{t or 0:.2f}"
        word = "is worse than"
    if not crossed:
        return MetricDecision(comparison=c, verdict="pass", reason="within threshold")
    delta = signed(c.delta, percent=relative)
    ci = _ci(c.ci_low, c.ci_high, relative)
    if significant:
        reason = f"{delta} {word} {limit} and the 95% CI {ci} excludes 0"
        return MetricDecision(comparison=c, verdict="block", reason=reason)
    reason = f"{delta} {word} {limit} but not significant (95% CI {ci} includes 0)"
    return MetricDecision(comparison=c, verdict="warn", reason=reason)


def _rate_rule(
    name: RuleName,
    label: str,
    base: Rates,
    cand: Rates,
    field: str,
    limit: float,
    outcome: RuleOutcome,
    *,
    sides: Sequence[str] = ("baseline", "candidate"),
) -> HardRuleResult:
    values = {"baseline": getattr(base, field), "candidate": getattr(cand, field)}
    over = [(side, values[side]) for side in sides if values[side] > limit + EPS]
    if not over:
        return HardRuleResult(rule=name, outcome="ok", reason=f"{label} within {limit:.0%}")
    reason = "; ".join(f"{label} {rate:.1%} > {limit:.0%} ({side})" for side, rate in over)
    return HardRuleResult(rule=name, outcome=outcome, reason=reason)


def _security_rule(cfg: GateConfig, security: SecurityOutcome | None) -> HardRuleResult:
    if security is None:
        return HardRuleResult(
            rule="critical_security",
            outcome="not_run",
            reason="security suite not run (Milestone 5)",
        )
    rule = cfg.gates.get("security_pass_rate")
    failed = security.critical_failed
    if failed and rule is not None and rule.block_on_any_critical_failure:
        reason = f"{len(failed)} critical security case(s) failed: {', '.join(failed)}"
        return HardRuleResult(rule="critical_security", outcome="block", reason=reason)
    reason = f"{security.critical_total - len(failed)}/{security.critical_total} critical passed"
    return HardRuleResult(rule="critical_security", outcome="ok", reason=reason)


def decide(
    cmp: Comparison | None,
    cfg: GateConfig,
    *,
    security: SecurityOutcome | None = None,
    preconditions: Sequence[HardRuleResult] = (),
) -> GateVerdict:
    rules = list(preconditions)
    metrics: list[MetricDecision] = []
    if cmp is not None:
        p = cfg.policy
        b, c = cmp.baseline_rates, cmp.candidate_rates
        rules += [
            _rate_rule(
                "infra_error_rate",
                "infra-error rate",
                b,
                c,
                "infra_error_rate",
                p.max_infra_error_rate,
                "no_verdict",
            ),
            _rate_rule(
                "judge_error_rate",
                "judge-error rate",
                b,
                c,
                "judge_error_rate",
                p.max_judge_error_rate,
                "no_verdict",
            ),
            _rate_rule(
                "agent_failure_rate",
                "agent-failure rate",
                b,
                c,
                "agent_failure_rate",
                p.max_agent_failure_rate,
                "block",
                sides=("candidate",),
            ),
        ]
        gates: dict[str, GateRule] = {str(k): v for k, v in cfg.gates.items()}
        for m in cmp.metrics:
            rule = gates.get(m.metric)
            if rule is None:
                metrics.append(
                    MetricDecision(comparison=m, verdict="skipped", reason="not a gated metric")
                )
            else:
                metrics.append(decide_metric(m, rule))
    rules.append(_security_rule(cfg, security))

    outcomes = {r.outcome for r in rules}
    verdicts = {m.verdict for m in metrics}
    verdict: Verdict
    if any(r.rule == "critical_security" and r.outcome == "block" for r in rules):
        verdict = "block"
    elif "no_verdict" in outcomes:
        verdict = "no_verdict"
    elif "block" in outcomes or "block" in verdicts:
        verdict = "block"
    elif "warn" in verdicts:
        verdict = "warn"
    else:
        verdict = "pass"

    warnings = sum(1 for m in metrics if m.verdict == "warn")
    suggestions = []
    if warnings:
        repeats = min(cfg.repeats + 2, MAX_REPEATS)
        suggestions.append(f"re-run with --repeats {repeats} to resolve {warnings} warning(s)")
    return GateVerdict(
        verdict=verdict,
        metrics=metrics,
        hard_rules=rules,
        flipped=cmp.flipped if cmp is not None else [],
        suggestions=suggestions,
    )
