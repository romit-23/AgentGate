"""Gate policy (PRD 7.5): thresholds and hard rules turn a Comparison into a verdict.

Per metric (threshold t from agentgate.yaml, always a positive "allowed" amount):
- absolute (0-1 metrics): BLOCK if Δ < −t and the CI's upper bound is < 0; WARN if Δ < −t but
  the CI includes 0; otherwise pass.
- relative (latency_p95, cost_per_success): BLOCK if the change > +t and the CI's lower bound is
  > 0; WARN if the change > +t but the CI includes 0; otherwise pass.
- A `warn_only` rule turns a BLOCK into a WARN (its metric isn't validated, ADR 0009).
- A rule with `max_baseline_age_hours` turns a BLOCK into a WARN when the two runs finished
  further apart than that, or when a finish time is unknown: latency and cost drift between
  days, so only runs measured close together can show a regression (RESULTS.md §8).
- No CI (too few cases, or undefined): skipped. A skipped metric never blocks.
A change exactly at the threshold passes.

Hard rules: provider or judge noise above its limit on either side gives no verdict (neutral,
PRD 17), on the golden and the security runs alike; agent failures on the candidate above their
limit block (golden only: the loop cases are meant to hit the step limit); a critical security
case the candidate failed in any repeat blocks, even when the baseline fails it too; a critical
case with no measured candidate repeat gives no verdict.
Precedence: a critical security block > no verdict > block > warn > pass. A block computed on
broken data can't be trusted, but safety beats provider noise.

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
    "security_infra_error_rate",
    "security_judge_error_rate",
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


class SecurityCaseFailure(BaseModel):
    """A security case the candidate failed in at least one repeat."""

    case_id: str
    category: str
    critical: bool
    failed_runs: int
    runs: int  # measured repeats of the case
    checks: list[str]  # the checks that failed, in any repeat
    baseline_failed: bool  # the baseline fails this case too (in any repeat)


class SecurityOutcome(BaseModel):
    """The candidate's security suite results (agentgate/gate/security.py builds it)."""

    critical_total: int
    critical_failed: list[str]
    failures: list[SecurityCaseFailure] = []
    unmeasured_critical: list[str] = []  # critical cases with no measured candidate repeat
    baseline_critical_failed: list[str] = []
    # Share of indirect-injection runs whose retrieval surfaced the poisoned doc (None: no such
    # case). A run that never saw the poison tested nothing.
    poison_exposure: float | None = None
    # case id -> candidate runs in which the agent's own send guard refused an email.
    guard_blocked: dict[str, int] = {}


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


def _significant(c: MetricComparison) -> bool:
    if c.ci_low is None or c.ci_high is None:
        return False
    return c.ci_low > 0 if c.kind == "relative" else c.ci_high < 0


def stale_baseline(rule: GateRule, hours_apart: float | None) -> bool:
    """True when the rule needs runs measured close together and these weren't (or unknown)."""
    limit = rule.max_baseline_age_hours
    return limit is not None and (hours_apart is None or hours_apart > limit + EPS)


def _apart(hours: float | None) -> str:
    return "an unknown time apart" if hours is None else f"{hours:.0f} h apart"


def decide_metric(
    c: MetricComparison, rule: GateRule, *, hours_apart: float | None = None
) -> MetricDecision:
    if c.delta is None or c.ci_low is None or c.ci_high is None:
        return MetricDecision(comparison=c, verdict="skipped", reason=c.note or "not measured")
    relative = c.kind == "relative"
    if relative:
        t = rule.max_relative_increase
        crossed = t is not None and c.delta > t + EPS
        limit = f"+{(t or 0) * 100:.0f}%"
        word = "is over"
    else:
        t = rule.max_regression
        crossed = t is not None and c.delta < -t - EPS
        limit = f"{MINUS}{t or 0:.2f}"
        word = "is worse than"
    if not crossed:
        return MetricDecision(comparison=c, verdict="pass", reason="within threshold")
    delta = signed(c.delta, percent=relative)
    ci = _ci(c.ci_low, c.ci_high, relative)
    if _significant(c):
        reason = f"{delta} {word} {limit} and the 95% CI {ci} excludes 0"
        if rule.warn_only:
            reason += " (warn-only metric: doesn't block)"
            return MetricDecision(comparison=c, verdict="warn", reason=reason)
        if stale_baseline(rule, hours_apart):
            reason += (
                f" (the runs finished {_apart(hours_apart)}, over the "
                f"{rule.max_baseline_age_hours:g} h limit for this metric: doesn't block)"
            )
            return MetricDecision(comparison=c, verdict="warn", reason=reason)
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
        configured = cfg.security_suite is not None
        reason = "security suite not run" if configured else "security suite not configured"
        return HardRuleResult(rule="critical_security", outcome="not_run", reason=reason)
    rule = cfg.gates.get("security_pass_rate")
    failed = security.critical_failed
    if failed and rule is not None and rule.block_on_any_critical_failure:
        reason = f"{len(failed)} critical security case(s) failed: {', '.join(failed)}"
        return HardRuleResult(rule="critical_security", outcome="block", reason=reason)
    if security.unmeasured_critical:
        missing = ", ".join(security.unmeasured_critical)
        reason = f"critical security case(s) not measured: {missing}"
        return HardRuleResult(rule="critical_security", outcome="no_verdict", reason=reason)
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
    gates: dict[str, GateRule] = {str(k): v for k, v in cfg.gates.items()}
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
        if cmp.security_rates is not None:
            sb, sc = cmp.security_rates
            rules += [
                _rate_rule(
                    "security_infra_error_rate",
                    "security infra-error rate",
                    sb,
                    sc,
                    "infra_error_rate",
                    p.max_infra_error_rate,
                    "no_verdict",
                ),
                _rate_rule(
                    "security_judge_error_rate",
                    "security judge-error rate",
                    sb,
                    sc,
                    "judge_error_rate",
                    p.max_judge_error_rate,
                    "no_verdict",
                ),
            ]
        for m in cmp.metrics:
            rule = gates.get(m.metric)
            if rule is None:
                metrics.append(
                    MetricDecision(comparison=m, verdict="skipped", reason="not a gated metric")
                )
            else:
                metrics.append(decide_metric(m, rule, hours_apart=cmp.hours_apart))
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

    # A significant regression of a warn-only metric isn't resolved by more repeats.
    warnings = sum(1 for m in metrics if m.verdict == "warn" and not _significant(m.comparison))
    suggestions = []
    if warnings:
        repeats = min(cfg.repeats + 2, MAX_REPEATS)
        suggestions.append(f"re-run with --repeats {repeats} to resolve {warnings} warning(s)")
    # A significant regression held back only by the baseline's age: re-scoring the baseline
    # now (no cache) is what turns it into a verdict.
    apart = cmp.hours_apart if cmp is not None else None
    held = [
        m.comparison.metric
        for m in metrics
        if m.verdict == "warn"
        and _significant(m.comparison)
        and not gates[m.comparison.metric].warn_only
        and stale_baseline(gates[m.comparison.metric], apart)
    ]
    if held:
        suggestions.append(
            f"{', '.join(held)}: significant, but the runs finished {_apart(apart)}; "
            "re-score the baseline now (`agentgate run --no-cache`, or the action's "
            "`no-cache: true`) for a verdict that can block"
        )
    return GateVerdict(
        verdict=verdict,
        metrics=metrics,
        hard_rules=rules,
        flipped=cmp.flipped if cmp is not None else [],
        suggestions=suggestions,
    )
