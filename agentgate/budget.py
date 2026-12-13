"""Budget rules shared by the runner and the pre-run estimate (ADR 0004, v0.3.0 C3).

`budget.max_usd_per_gate_run` above 0 is a cap: work stops once spend REACHES it (`>=`), and a
run whose estimate is over it doesn't start. A cap of 0 is fail-closed: no paid call is allowed.
Config validation already requires `judge: none` and no PII judge with it, so the only possible
spend is the agent's own; free case-runs go on, and the first reported spend stops new
case-runs (`spent > 0`), which ends the run as `budget_exceeded`.

The runner learns the agent's spend only when a case-run returns, so up to `runner.concurrency`
case-runs can be in flight when the first spend is seen.
"""

from __future__ import annotations

from typing import Literal

from agentgate.config import GateConfig

Suite = Literal["golden", "security"]


def budget_reached(spent: float, cap: float) -> bool:
    """True once no new case-run may start: `spent > 0` for a $0 cap, else `spent >= cap`."""
    if cap == 0:
        return spent > 0
    return spent >= cap


def estimate_allows(total: float, budget: float) -> bool:
    """True if a run estimated at `total` may start. Refused only when `total > budget`, so a $0
    budget admits exactly a $0 estimate."""
    return total <= budget


def fallback_usd_per_case_run(cfg: GateConfig, suite: Suite) -> float:
    """The per-case-run estimate when no earlier run with this fingerprint exists.

    Without a judge the estimate is agent spend only, and with no history it is 0: the config
    fallbacks are agent + judge figures. The runner's cap still stops a paid agent (see above).
    """
    if not cfg.judge.enabled:
        return 0.0
    if suite == "security" and cfg.security is not None:
        return cfg.security.fallback_usd_per_case_run
    return cfg.budget.fallback_usd_per_case_run
