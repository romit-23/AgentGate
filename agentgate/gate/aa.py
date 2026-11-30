"""A/A test: gate a version against itself, so every block is a false block (PRD 8).

Each trial is an ordinary gate run: the candidate is always scored fresh, and the baseline is the
newest cached run of the version. After the first trial that is the previous trial's candidate, so
neighbouring trials share a run. `pair_verdicts` replays the gate on every ordered pair of the
runs at no cost. Those pairs reuse runs even more, so they are extra evidence, not extra trials.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from pydantic import BaseModel

from agentgate.adapters.base import Case
from agentgate.config import ConfigError, GateConfig
from agentgate.gate.compare import compare_runs
from agentgate.gate.data import RunData
from agentgate.gate.orchestrate import comparability, run_status
from agentgate.gate.policy import GateVerdict, decide
from agentgate.gate.security import security_outcome
from agentgate.reporters.json_report import GateReport

CONFIDENCE = 0.95


class AATrial(BaseModel):
    number: int
    verdict: str
    reasons: list[str]  # what blocked, warned or prevented a verdict
    deltas: dict[str, float | None]  # per gated metric
    decision_id: str
    version_id: str | None
    baseline_run_id: str | None
    candidate_run_id: str | None
    baseline_security_run_id: str | None
    candidate_security_run_id: str | None
    baseline_cached: bool
    cost_usd: float


class AAPair(BaseModel):
    baseline_run_id: str
    candidate_run_id: str
    verdict: str
    reasons: list[str]


class AAReport(BaseModel):
    ref: str
    version_id: str | None
    git_sha: str  # of the gate's own checkout
    dataset_id: str
    judge_fingerprint: str
    repeats: int
    requested: int
    trials: list[AATrial]
    pairs: list[AAPair]
    stopped: str | None  # why fewer trials ran than requested
    cost_usd: float

    @property
    def decided(self) -> int:
        return sum(t.verdict != "no_verdict" for t in self.trials)

    @property
    def blocked(self) -> int:
        return sum(t.verdict == "block" for t in self.trials)

    @property
    def complete(self) -> bool:
        return self.decided == self.requested


def upper_bound(blocked: int, n: int, confidence: float = CONFIDENCE) -> float:
    """One-sided Clopper-Pearson upper bound on the block rate, given `blocked` of `n` trials."""
    if n < 1 or blocked >= n:
        return 1.0

    def cdf(p: float) -> float:
        return sum(math.comb(n, k) * p**k * (1 - p) ** (n - k) for k in range(blocked + 1))

    low, high = 0.0, 1.0
    for _ in range(60):
        mid = (low + high) / 2
        if cdf(mid) > 1 - confidence:
            low = mid
        else:
            high = mid
    return high


def verdict_reasons(v: GateVerdict) -> list[str]:
    out = [
        f"{m.comparison.metric}: {m.reason}" for m in v.metrics if m.verdict in ("block", "warn")
    ]
    return out + [
        f"{r.rule}: {r.reason}" for r in v.hard_rules if r.outcome in ("block", "no_verdict")
    ]


def _trial(number: int, report: GateReport) -> AATrial:
    b, c = report.baseline, report.candidate
    if b.version_id and c.version_id and b.version_id != c.version_id:
        raise ConfigError(
            f"not an A/A trial: versions {b.version_id[:12]} and {c.version_id[:12]} differ"
        )
    if b.run_id is not None and b.run_id == c.run_id:
        raise ConfigError("not an A/A trial: both sides are the same run")
    return AATrial(
        number=number,
        verdict=report.verdict.verdict,
        reasons=verdict_reasons(report.verdict),
        deltas={m.comparison.metric: m.comparison.delta for m in report.verdict.metrics},
        decision_id=report.decision_id,
        version_id=c.version_id or b.version_id,
        baseline_run_id=b.run_id,
        candidate_run_id=c.run_id,
        baseline_security_run_id=b.security_run_id,
        candidate_security_run_id=c.security_run_id,
        baseline_cached=b.cached,
        cost_usd=b.cost_usd + c.cost_usd,
    )


async def run_trials(
    gate: Callable[[], Awaitable[GateReport]],
    *,
    trials: int,
    max_usd: float,
    run_usd: float,
    on_trial: Callable[[AATrial], None] = lambda t: None,
) -> tuple[list[AATrial], str | None]:
    """Up to `trials` gate runs, one after the other. Returns them and why it stopped early.

    A trial starts only if one more scored run (`run_usd`, or the dearest seen) fits the cap. The
    first trial may need two runs (a cold baseline); each run has its own cap (ADR 0004).
    """
    done: list[AATrial] = []
    for number in range(1, trials + 1):
        spent = sum(t.cost_usd for t in done)
        expected = max([run_usd, *(t.cost_usd for t in done if t.baseline_cached)])
        if spent + expected > max_usd:
            return done, f"the ${max_usd:.2f} cap (spent ${spent:.2f})"
        trial = _trial(number, await gate())
        done.append(trial)
        on_trial(trial)
        if trial.verdict == "no_verdict":
            # Usually the provider or the budget: paying for more of the same is pointless.
            return done, f"trial {number} gave no verdict"
    return done, None


@dataclass(frozen=True)
class RunPair:
    """A golden run and its security run, of one scoring of the version."""

    golden: RunData
    security: RunData | None


def pair_verdicts(runs: Sequence[RunPair], cfg: GateConfig, suite: list[Case]) -> list[AAPair]:
    """The gate's verdict for every ordered pair of runs. Pure: nothing is stored."""
    out = []
    for base, cand in itertools.permutations(runs, 2):
        checks = run_status(base.golden, cand.golden) + comparability(base.golden, cand.golden)
        security = sec_pair = None
        if base.security is not None and cand.security is not None:
            checks += run_status(base.security, cand.security, "security run")
            checks += comparability(base.security, cand.security, "security runs")
            security = security_outcome(base.security, cand.security, suite)
            sec_pair = (base.security, cand.security)
        usable = all(c.outcome != "no_verdict" for c in checks)
        cmp = compare_runs(base.golden, cand.golden, cfg, security=sec_pair) if usable else None
        verdict = decide(cmp, cfg, security=security, preconditions=checks)
        out.append(
            AAPair(
                baseline_run_id=base.golden.run.run_id,
                candidate_run_id=cand.golden.run.run_id,
                verdict=verdict.verdict,
                reasons=verdict_reasons(verdict),
            )
        )
    return out


def _delta(value: float | None) -> str:
    return "n/a" if value is None else f"{value:+.3f}"


def render_markdown(r: AAReport) -> str:
    bound = f"{upper_bound(r.blocked, r.decided):.0%}" if r.decided else "n/a"
    lines = [
        f"A/A test: {r.blocked} of {r.decided} trials blocked "
        f"(95% upper bound on the false-block rate: {bound})",
        "",
    ]
    if r.stopped:
        lines += [f"Stopped after {len(r.trials)} of {r.requested} trials: {r.stopped}.", ""]
    metrics = list(dict.fromkeys(m for t in r.trials for m in t.deltas))
    lines += [
        "| Trial | Verdict | Baseline run | Candidate run | " + " | ".join(metrics) + " | Cost |",
        "|---" * (5 + len(metrics)) + "|",
    ]
    for t in r.trials:
        deltas = " | ".join(_delta(t.deltas.get(m)) for m in metrics)
        lines.append(
            f"| {t.number} | {t.verdict} | {(t.baseline_run_id or 'none')[:8]} | "
            f"{(t.candidate_run_id or 'none')[:8]} | {deltas} | ${t.cost_usd:.2f} |"
        )
    for t in r.trials:
        lines += [f"- Trial {t.number}: {reason}" for reason in t.reasons]
    if r.pairs:
        counts = {v: sum(p.verdict == v for p in r.pairs) for v in ("pass", "warn", "block")}
        none = len(r.pairs) - sum(counts.values())
        lines += [
            "",
            f"All {len(r.pairs)} ordered pairs of the runs (not independent): "
            f"{counts['block']} block, {counts['warn']} warn, {counts['pass']} pass"
            + (f", {none} no verdict" if none else "")
            + ".",
        ]
        for p in r.pairs:
            if p.verdict == "block":
                why = "; ".join(p.reasons)
                lines.append(f"- {p.baseline_run_id[:8]} -> {p.candidate_run_id[:8]}: {why}")
    lines += [
        "",
        f"Ref {r.ref}, version `{r.version_id or 'unknown'}`, K={r.repeats}, dataset "
        f"`{r.dataset_id[:12]}`, judge `{r.judge_fingerprint}`, gate git {r.git_sha[:12]}, "
        f"cost ${r.cost_usd:.2f}.",
    ]
    return "\n".join(lines)
