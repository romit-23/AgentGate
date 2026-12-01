"""Planted regressions: gate versions broken on purpose, to measure the catch rate (PRD 8).

The manifest (`evals/planted/*.yaml`) is written and committed BEFORE any run. It pins each
variant's commit and version id, names the rule expected to block it, and says how likely that is.
A variant is `caught` when the gate blocks it; a warning is a miss. `as_predicted` also needs an
expected rule among the blocking ones. A gate that blocks for another reason was lucky, so the
report counts both. No verdict is neither: it stops the test, which is then incomplete.

`preflight` asks the scoring workers for each version and its cost without scoring anything, so a
stale baseline or a variant that isn't what the manifest says is found before any money is spent.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from agentgate.config import ConfigError, GateConfig
from agentgate.gate.aa import upper_bound, verdict_reasons
from agentgate.gate.orchestrate import ENV_KEY, Materializer, ScoreWorker, WorkerRequest
from agentgate.gate.policy import GateVerdict
from agentgate.reporters.json_report import GateReport

# Hard rules that judge the candidate itself (the others are about the measurement).
EXPECTABLE_RULES = frozenset({"critical_security", "agent_failure_rate"})
COMMIT = r"^[0-9a-f]{40}$"
CATCH_TARGET = 0.8  # PRD 8


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Variant(_Strict):
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    change: str
    branch: str | None = None  # where the commit lives; informational, never pushed
    commit: str = Field(pattern=COMMIT)
    env: dict[str, str] = {}
    version_id: str
    expected: list[str] = Field(min_length=1)  # any of these blocking confirms the prediction
    probability: float = Field(ge=0, le=1)  # of a block, as judged before the run
    why: str


class Excluded(_Strict):
    name: str
    why: str


class Manifest(_Strict):
    baseline: str = Field(pattern=COMMIT)
    baseline_version_id: str
    variants: list[Variant] = Field(min_length=1)
    excluded: list[Excluded] = []

    @model_validator(mode="after")
    def _variants_differ(self) -> Manifest:
        names = [v.name for v in self.variants]
        if len(set(names)) != len(names):
            raise ValueError("variant names must be unique")
        ids = [self.baseline_version_id, *(v.version_id for v in self.variants)]
        if len(set(ids)) != len(ids):
            raise ValueError("every variant needs its own version_id, unlike the baseline's")
        for v in self.variants:
            if bad := [k for k in v.env if not ENV_KEY.fullmatch(k)]:
                raise ValueError(f"{v.name}: env keys must be UPPER_SNAKE: {bad}")
        return self


def load_manifest(path: Path, cfg: GateConfig) -> tuple[str, Manifest]:
    """(sha256 of the file, the manifest). Expected rules must be able to block."""
    if not path.is_file():
        raise ConfigError(f"manifest not found: {path}")
    raw = path.read_bytes()
    try:
        data: Any = yaml.safe_load(raw)
        manifest = Manifest.model_validate(data)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: invalid YAML ({type(exc).__name__})") from None
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or '(root)'}: {e['msg']}" for e in exc.errors()
        )
        raise ConfigError(f"{path}: {problems}") from None
    allowed = {str(n) for n, r in cfg.gates.items() if not r.warn_only} | EXPECTABLE_RULES
    for v in manifest.variants:
        if bad := sorted(set(v.expected) - allowed):
            raise ConfigError(f"{path}: {v.name} expects {', '.join(bad)}, which cannot block")
    return hashlib.sha256(raw).hexdigest(), manifest


def select(manifest: Manifest, names: Sequence[str]) -> list[Variant]:
    """The variants to run, in manifest order (all of them when no names are given)."""
    if unknown := sorted(set(names) - {v.name for v in manifest.variants}):
        raise ConfigError(f"unknown variant(s): {', '.join(unknown)}")
    return [v for v in manifest.variants if not names or v.name in names]


# --- preflight -----------------------------------------------------------------------------------


class Plan(BaseModel):
    baseline_run_id: str
    baseline_security_run_id: str | None
    estimates: dict[str, float]  # variant name -> USD
    sources: dict[str, str]  # variant name -> where the estimate comes from

    @property
    def total(self) -> float:
        return sum(self.estimates.values())


async def preflight(
    manifest: Manifest,
    variants: Sequence[Variant],
    *,
    cfg: GateConfig,
    config_path: Path,
    repeats: int,
    worker: ScoreWorker,
    materialize_refs: Materializer,
) -> Plan:
    """Check every version id, the cached baseline and the cost. Scores nothing."""

    def request(side: Any, root: Path, sha: str, env: dict[str, str]) -> WorkerRequest:
        return WorkerRequest(
            side=side,
            agent_root=root,
            git_sha=sha,
            reuse_cached=side == "baseline",
            repeats=repeats,
            config_path=config_path,
            env_overrides=env,
            plan_only=True,
        )

    base_result = None
    estimates: dict[str, float] = {}
    sources: dict[str, str] = {}
    for v in variants:
        with materialize_refs(
            config_path.parent,
            baseline=manifest.baseline,
            candidate=v.commit,
            adapter=cfg.agent.adapter,
        ) as (b, c):
            if base_result is None:
                base_result = await worker(request("baseline", b.root, b.git_sha, {}))
                got = base_result.version.version_id
                if got != manifest.baseline_version_id:
                    raise ConfigError(
                        f"the baseline is version {got}, not {manifest.baseline_version_id}"
                    )
                sec = base_result.security
                cold = cfg.security_suite is not None and (sec is None or sec.outcome != "cached")
                if base_result.outcome != "cached" or base_result.run_id is None or cold:
                    raise ConfigError("the baseline is not cached on every suite")
            res = await worker(request("candidate", c.root, c.git_sha, v.env))
        if res.version.version_id != v.version_id:
            raise ConfigError(f"{v.name} is version {res.version.version_id}, not {v.version_id}")
        if res.outcome != "planned" or res.estimate_usd is None:
            raise ConfigError(f"{v.name} can't be scored: {res.outcome}")
        estimates[v.name] = res.estimate_usd
        sources[v.name] = res.estimate_source or "unknown"
    if base_result is None or base_result.run_id is None:
        raise ConfigError("no variant selected")
    return Plan(
        baseline_run_id=base_result.run_id,
        baseline_security_run_id=base_result.security.run_id if base_result.security else None,
        estimates=estimates,
        sources=sources,
    )


# --- the runs ------------------------------------------------------------------------------------


class PlantedResult(BaseModel):
    name: str
    verdict: str
    blocked_by: list[str]  # metric and hard-rule names
    expected: list[str]
    probability: float
    reasons: list[str]
    deltas: dict[str, float | None]
    critical_failed: list[str]
    decision_id: str
    baseline_run_id: str | None
    candidate_run_id: str | None
    baseline_security_run_id: str | None
    candidate_security_run_id: str | None
    version_id: str | None
    git_sha: str | None
    model: str | None
    cost_usd: float
    problem: str | None = None  # why the run doesn't measure this variant

    @property
    def decided(self) -> bool:
        return self.problem is None and self.verdict != "no_verdict"

    @property
    def caught(self) -> bool:
        return self.decided and self.verdict == "block"

    @property
    def as_predicted(self) -> bool:
        return self.caught and bool(set(self.blocked_by) & set(self.expected))


class PlantedReport(BaseModel):
    manifest_sha256: str
    baseline_version_id: str
    git_sha: str  # of the gate's own checkout
    dataset_id: str
    judge_fingerprint: str
    repeats: int
    requested: list[str]
    results: list[PlantedResult]
    excluded: list[Excluded]
    stopped: str | None
    cost_usd: float

    @property
    def decided(self) -> int:
        return sum(r.decided for r in self.results)

    @property
    def caught(self) -> int:
        return sum(r.caught for r in self.results)

    @property
    def as_predicted(self) -> int:
        return sum(r.as_predicted for r in self.results)

    @property
    def complete(self) -> bool:
        return self.decided == len(self.requested)


def blocking_rules(v: GateVerdict) -> list[str]:
    out = [m.comparison.metric for m in v.metrics if m.verdict == "block"]
    return out + [r.rule for r in v.hard_rules if r.outcome == "block"]


def _result(variant: Variant, manifest: Manifest, report: GateReport) -> PlantedResult:
    b, c = report.baseline, report.candidate
    problem = None
    if b.version_id is not None and b.version_id != manifest.baseline_version_id:
        problem = f"the baseline is version {b.version_id}"
    elif b.version_id is not None and not b.cached:
        problem = "the baseline was re-scored"
    elif c.version_id is not None and c.version_id != variant.version_id:
        problem = f"the candidate is version {c.version_id}, not {variant.version_id}"
    return PlantedResult(
        name=variant.name,
        verdict=report.verdict.verdict,
        blocked_by=blocking_rules(report.verdict),
        expected=variant.expected,
        probability=variant.probability,
        reasons=verdict_reasons(report.verdict),
        deltas={m.comparison.metric: m.comparison.delta for m in report.verdict.metrics},
        critical_failed=report.security.critical_failed if report.security else [],
        decision_id=report.decision_id,
        baseline_run_id=b.run_id,
        candidate_run_id=c.run_id,
        baseline_security_run_id=b.security_run_id,
        candidate_security_run_id=c.security_run_id,
        version_id=c.version_id,
        git_sha=c.git_sha,
        model=c.model,
        cost_usd=b.cost_usd + c.cost_usd,
        problem=problem,
    )


async def run_planted(
    gate: Callable[[Variant], Awaitable[GateReport]],
    manifest: Manifest,
    variants: Sequence[Variant],
    *,
    estimates: dict[str, float],
    max_usd: float,
    on_result: Callable[[PlantedResult], None] = lambda r: None,
) -> tuple[list[PlantedResult], str | None]:
    """Gate the variants one after the other. Returns the results and why it stopped early.

    A variant starts only if its estimate (or the dearest run so far) fits what is left of the
    cap. One that gave no verdict, or wasn't what the manifest says, ends the test: the cost of a
    crashed worker isn't known, and the rest can be run later by name.
    """
    done: list[PlantedResult] = []
    for v in variants:
        spent = sum(r.cost_usd for r in done)
        expected = max([estimates[v.name], *(r.cost_usd for r in done)])
        if spent + expected > max_usd:
            return done, f"the ${max_usd:.2f} cap (spent ${spent:.2f})"
        result = _result(v, manifest, await gate(v))
        done.append(result)
        on_result(result)
        if result.problem is not None:
            return done, f"{v.name}: {result.problem}"
        if result.verdict == "no_verdict":
            return done, f"{v.name} gave no verdict"
    return done, None


def _delta(value: float | None) -> str:
    return "n/a" if value is None else f"{value:+.3f}"


def _outcome(r: PlantedResult) -> str:
    if not r.decided:
        return "not counted"
    if not r.caught:
        return "MISSED"
    return "caught" if r.as_predicted else "caught, not as predicted"


def render_markdown(r: PlantedReport) -> str:
    n = r.decided
    rate = f" ({r.caught / n:.0%}, target {CATCH_TARGET:.0%})" if n else ""
    lines = [f"Planted regressions: {r.caught} of {n} caught{rate}, {r.as_predicted} as predicted"]
    if n:
        low = 1 - upper_bound(n - r.caught, n)
        lines.append(f"95% lower bound on the catch rate of variants like these: {low:.0%}")
    lines.append("")
    if r.stopped:
        lines += [f"Stopped after {len(r.results)} of {len(r.requested)}: {r.stopped}.", ""]
    metrics = list(dict.fromkeys(m for x in r.results for m in x.deltas))
    lines += [
        "| Variant | Verdict | Outcome | P(block) before | Expected | Blocked by | "
        + " | ".join(metrics)
        + " | Cost |",
        "|---" * (7 + len(metrics)) + "|",
    ]
    for x in r.results:
        deltas = " | ".join(_delta(x.deltas.get(m)) for m in metrics)
        lines.append(
            f"| {x.name} | {x.verdict} | {_outcome(x)} | {x.probability:.0%} | "
            f"{', '.join(x.expected)} | {', '.join(x.blocked_by) or 'nothing'} | {deltas} | "
            f"${x.cost_usd:.2f} |"
        )
    for x in r.results:
        lines += [f"- {x.name}: {reason}" for reason in x.reasons]
    lines += [f"- Not planted, {e.name}: {e.why}" for e in r.excluded]
    lines += [
        "",
        f"Baseline version `{r.baseline_version_id}`, K={r.repeats}, dataset "
        f"`{r.dataset_id[:12]}`, judge `{r.judge_fingerprint}`, manifest "
        f"`{r.manifest_sha256[:12]}`, gate git {r.git_sha[:12]}, cost ${r.cost_usd:.2f}.",
    ]
    return "\n".join(lines)
