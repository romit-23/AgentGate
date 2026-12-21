"""One gate run: score both versions, compare them, decide, report, store (PRD 7.5).

- Each version is scored by a worker subprocess (`python -m agentgate _score`) that imports the
  CURRENT gate code and that version's agent code: two versions of the agent package can't live
  in one Python process. The baseline may come from the cache; the candidate never does.
- The two sides are scored one after the other, each under its own budget cap (ADR 0004). A side
  that can't be scored (estimate over budget, run failed or hit the cap, worker crashed) ends the
  gate with no verdict, and the decision is still stored.
- With a security suite configured, each worker also scores it as a second eval run (ADR 0005).
  A side whose security run is missing or unusable also ends the gate with no verdict.
- `compare_stored` replays the same comparison on two stored runs, at no cost.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import sys
import tempfile
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

from agentgate.config import ConfigError, GateConfig
from agentgate.gate.compare import POWER_CONTEXT, Comparison, compare_runs
from agentgate.gate.data import RunData, SuiteResult, WorkerResult
from agentgate.gate.policy import HardRuleResult, SecurityOutcome, decide
from agentgate.gate.security import security_outcome
from agentgate.gate.versions import Materialized
from agentgate.provenance import read_dataset
from agentgate.reporters.json_report import GateReport, SideInfo
from agentgate.store import DecisionRecord, GateStore

logger = logging.getLogger(__name__)

Side = Literal["baseline", "candidate"]
USABLE = frozenset({"cached", "completed"})
ENV_KEY = re.compile(r"[A-Z][A-Z0-9_]*")


class WorkerRequest(BaseModel):
    side: Side
    agent_root: Path
    git_sha: str
    reuse_cached: bool
    repeats: int
    limit: int | None = None
    concurrency: int | None = None
    config_path: Path
    env_overrides: dict[str, str] = {}
    plan_only: bool = False  # report the version and the estimate, score nothing


class WorkerFailed(Exception):
    def __init__(self, side: str, code: int | None) -> None:
        super().__init__(f"{side} scoring failed (exit {code})")
        self.side = side
        self.code = code


ScoreWorker = Callable[[WorkerRequest], Awaitable[WorkerResult]]
Materializer = Callable[..., contextlib.AbstractContextManager[tuple[Materialized, Materialized]]]


def worker_argv(req: WorkerRequest, result_file: Path) -> list[str]:
    argv = [
        sys.executable,
        "-m",
        "agentgate",
        "_score",
        "--agent-root",
        str(req.agent_root),
        "--git-sha",
        req.git_sha,
        "--result-file",
        str(result_file),
        "--config",
        str(req.config_path),
        "--repeats",
        str(req.repeats),
    ]
    if req.reuse_cached:
        argv.append("--reuse-cached")
    if req.plan_only:
        argv.append("--plan-only")
    if req.limit is not None:
        argv += ["--limit", str(req.limit)]
    if req.concurrency is not None:
        argv += ["--concurrency", str(req.concurrency)]
    return argv


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


async def subprocess_worker(req: WorkerRequest) -> WorkerResult:
    """Score one version in a child process. Its output goes to our stderr, so our stdout stays
    the clean markdown report. The child is killed if we are cancelled (Ctrl-C)."""
    fd, name = tempfile.mkstemp(prefix="agentgate-result-", suffix=".json")
    os.close(fd)
    result_file = Path(name)
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *worker_argv(req, result_file),
            env={**os.environ, **req.env_overrides},
            stdout=sys.stderr,
            stderr=None,
        )
        code = await proc.wait()
        text = await asyncio.to_thread(_read_text, result_file)
        if code != 0 or not text:
            raise WorkerFailed(req.side, code)
        try:
            return WorkerResult.model_validate_json(text)
        except ValidationError:
            raise WorkerFailed(req.side, code) from None
    finally:
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()
        await asyncio.to_thread(result_file.unlink, missing_ok=True)


def _status(side: Side, m: Materialized, res: WorkerResult, budget: float) -> str:
    head = f"{side:<9} {m.label} ({m.git_sha[:7]}) → version {res.version.version_id[:12]}"
    if res.outcome == "cached":
        return f"{head}: cached run {(res.run_id or '')[:8]} ($0.00)"
    if res.outcome == "over_estimate":
        return f"{head}: estimate ${res.estimate_usd or 0:.2f} > ${budget:.2f}, not run"
    spent = res.cost_usd + res.judge_cost_usd
    line = f"{head}: run {(res.run_id or '')[:8]} {res.outcome}"
    if res.security is not None:
        sec = res.security
        line += f", security run {(sec.run_id or '')[:8]} {sec.outcome}"
    return f"{line}, ${spent:.2f}"


def _failure(side: Side, res: WorkerResult, budget: float) -> HardRuleResult:
    if res.outcome == "over_estimate":
        reason = (
            f"budget exceeded, no verdict: {side} estimate ${res.estimate_usd or 0:.2f} "
            f"> ${budget:.2f}"
        )
    elif res.outcome == "budget_exceeded":
        reason = f"budget exceeded, no verdict: the {side} run hit the ${budget:.2f} cap"
    else:
        reason = f"the {side} run {res.outcome}"
    return HardRuleResult(rule="run_status", outcome="no_verdict", reason=reason)


def _security_failure(side: Side, sec: SuiteResult | None, budget: float) -> HardRuleResult:
    if sec is None:
        reason = f"the {side} security suite was not scored"
    elif sec.outcome == "budget_exceeded":
        reason = f"budget exceeded, no verdict: the {side} security run hit the ${budget:.2f} cap"
    else:
        reason = f"the {side} security run {sec.outcome}"
    return HardRuleResult(rule="run_status", outcome="no_verdict", reason=reason)


def comparability(base: RunData, cand: RunData, label: str = "runs") -> list[HardRuleResult]:
    """Both runs must measure the same thing, or a difference means nothing."""
    b, c = base.run, cand.run
    problems = []
    if b.dataset_id != c.dataset_id:
        problems.append("different datasets")
    if b.judge_fingerprint != c.judge_fingerprint:
        problems.append("different judges")
    if b.repeats != c.repeats:
        problems.append(f"different repeats ({b.repeats} vs {c.repeats})")
    if b.case_limit != c.case_limit:
        problems.append("different case limits")
    if b.embedding_model != c.embedding_model:
        problems.append("different embedding models (the KB is ingested for one of them)")
    if problems:
        reason = f"{label} are not comparable: " + ", ".join(problems)
        return [HardRuleResult(rule="comparable", outcome="no_verdict", reason=reason)]
    return [
        HardRuleResult(rule="comparable", outcome="ok", reason=f"{label}: same dataset and judge")
    ]


def run_status(base: RunData, cand: RunData, label: str = "run") -> list[HardRuleResult]:
    bad = [
        f"{side} {label} {d.run.run_id[:8]} is {d.run.status}"
        for side, d in (("baseline", base), ("candidate", cand))
        if d.run.status != "completed"
    ]
    if bad:
        return [HardRuleResult(rule="run_status", outcome="no_verdict", reason="; ".join(bad))]
    return []


def _reasons(report: GateReport) -> list[str]:
    v = report.verdict
    out = [
        f"{m.comparison.metric}: {m.reason}" for m in v.metrics if m.verdict in ("block", "warn")
    ]
    out += [f"{r.rule}: {r.reason}" for r in v.hard_rules if r.outcome in ("block", "no_verdict")]
    return out


async def finish(
    *,
    cfg: GateConfig,
    store: GateStore,
    baseline: SideInfo,
    candidate: SideInfo,
    base: RunData | None,
    cand: RunData | None,
    preconditions: list[HardRuleResult],
    cases: int | None,
    dataset_id: str | None,
    judge_fingerprint: str | None,
    pr_number: int | None,
    git_sha: str,
    base_sec: RunData | None = None,
    cand_sec: RunData | None = None,
) -> GateReport:
    """Compare (when possible), decide, build the report and store the decision."""
    cmp: Comparison | None = None
    security: SecurityOutcome | None = None
    security_cases: int | None = None
    sec_pair: tuple[RunData, RunData] | None = None
    if base_sec is not None and cand_sec is not None and cfg.security_suite is not None:
        checks = run_status(base_sec, cand_sec, "security run")
        checks += comparability(base_sec, cand_sec, "security runs")
        suite_hash, suite = await asyncio.to_thread(read_dataset, cfg.security_suite)
        if suite_hash != cand_sec.run.dataset_id:
            checks.append(
                HardRuleResult(
                    rule="comparable",
                    outcome="no_verdict",
                    reason="the security suite changed since the security runs were scored",
                )
            )
        preconditions = preconditions + checks
        if all(p.outcome != "no_verdict" for p in checks):
            security = security_outcome(base_sec, cand_sec, suite)
            security_cases = cand_sec.run.case_limit or len(suite)
            sec_pair = (base_sec, cand_sec)
    if base is not None and cand is not None:
        preconditions = preconditions + run_status(base, cand) + comparability(base, cand)
        if all(p.outcome != "no_verdict" for p in preconditions):
            cmp = compare_runs(base, cand, cfg, security=sec_pair)
    verdict = decide(cmp, cfg, security=security, preconditions=preconditions)
    scored = cand or base
    report = GateReport(
        decision_id=str(uuid.uuid4()),
        verdict=verdict,
        baseline=baseline,
        candidate=candidate,
        cases=cases,
        security_cases=security_cases,
        repeats=scored.run.repeats if scored is not None else None,
        dataset_id=dataset_id,
        judge_fingerprint=judge_fingerprint,
        stats=cfg.stats,
        security=security,
        created_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )
    await store.record_decision(
        DecisionRecord(
            decision_id=report.decision_id,
            baseline_run_id=baseline.run_id,
            candidate_run_id=candidate.run_id,
            baseline_ref=baseline.ref,
            candidate_ref=candidate.ref,
            verdict=verdict.verdict,
            metric_deltas=[m.model_dump(mode="json") for m in verdict.metrics],
            reasons=_reasons(report),
            flipped_cases=[f.model_dump(mode="json") for f in verdict.flipped],
            # With the per-metric MDE (A3), so `agentgate report` and the dashboard show it too.
            report=report.model_dump(mode="json", context=POWER_CONTEXT),
            seed=cfg.stats.seed,
            resamples=cfg.stats.resamples,
            pr_number=pr_number,
            git_sha=git_sha,
        )
    )
    logger.info(
        "gate.decision",
        extra={
            "decision_id": report.decision_id,
            "verdict": verdict.verdict,
            "baseline_run_id": baseline.run_id,
            "candidate_run_id": candidate.run_id,
        },
    )
    return report


def _side(m: Materialized, res: WorkerResult | None) -> SideInfo:
    if res is None:
        return SideInfo(ref=m.label, git_sha=m.git_sha)
    usable = res.outcome in USABLE
    return SideInfo(
        ref=m.label,
        git_sha=m.git_sha,
        version_id=res.version.version_id,
        model=res.version.model,
        run_id=res.run_id if usable else None,
        security_run_id=(
            res.security.run_id
            if res.security is not None and res.security.outcome in USABLE
            else None
        ),
        cached=res.outcome == "cached"
        and (res.security is None or res.security.outcome == "cached"),
        cost_usd=res.cost_usd + res.judge_cost_usd,
        estimate_usd=res.estimate_usd,
    )


async def run_gate(
    *,
    cfg: GateConfig,
    config_path: Path,  # absolute: the workers run with their own cwd handling
    repo: Path,
    baseline_ref: str,
    candidate_ref: str,
    repeats: int,
    limit: int | None,
    concurrency: int | None,
    use_cache: bool,
    candidate_env: dict[str, str],
    pr_number: int | None,
    cases: int,
    dataset_id: str,
    judge_fingerprint: str,
    git_sha: str,
    worker: ScoreWorker,
    store: GateStore,
    materialize_refs: Materializer,
    echo: Callable[[str], None],
) -> GateReport:
    started = time.monotonic()
    budget = cfg.budget.max_usd_per_gate_run
    results: dict[Side, WorkerResult | None] = {"baseline": None, "candidate": None}
    preconditions: list[HardRuleResult] = []
    data: dict[Side, RunData] = {}
    data_sec: dict[Side, RunData] = {}
    with materialize_refs(
        repo, baseline=baseline_ref, candidate=candidate_ref, adapter=cfg.agent.adapter
    ) as (b, c):
        sides: dict[Side, Materialized] = {"baseline": b, "candidate": c}
        for side, m in sides.items():
            req = WorkerRequest(
                side=side,
                agent_root=m.root,
                git_sha=m.git_sha,
                reuse_cached=use_cache and side == "baseline",
                repeats=repeats,
                limit=limit,
                concurrency=concurrency,
                config_path=config_path,
                env_overrides=candidate_env if side == "candidate" else {},
            )
            try:
                res = await worker(req)
            except WorkerFailed as exc:
                preconditions.append(
                    HardRuleResult(rule="run_status", outcome="no_verdict", reason=str(exc))
                )
                break
            results[side] = res
            echo(_status(side, m, res, budget))
            if res.outcome not in USABLE or res.run_id is None:
                preconditions.append(_failure(side, res, budget))
                break
            data[side] = await store.load_run(res.run_id)
            if cfg.security_suite is not None:
                sec = res.security
                if sec is None or sec.outcome not in USABLE or sec.run_id is None:
                    preconditions.append(_security_failure(side, sec, budget))
                    break
                data_sec[side] = await store.load_run(sec.run_id)

    report = await finish(
        cfg=cfg,
        store=store,
        baseline=_side(b, results["baseline"]),
        candidate=_side(c, results["candidate"]),
        base=data.get("baseline"),
        cand=data.get("candidate"),
        preconditions=preconditions,
        cases=limit or cases,
        dataset_id=dataset_id,
        judge_fingerprint=judge_fingerprint,
        pr_number=pr_number,
        git_sha=git_sha,
        base_sec=data_sec.get("baseline"),
        cand_sec=data_sec.get("candidate"),
    )
    logger.info("gate.done", extra={"duration_s": round(time.monotonic() - started, 1)})
    return report


async def compare_stored(
    *,
    cfg: GateConfig,
    baseline_run_id: str,
    candidate_run_id: str,
    store: GateStore,
    pr_number: int | None,
    git_sha: str,
    baseline_security_run_id: str | None = None,
    candidate_security_run_id: str | None = None,
) -> GateReport:
    base = await store.load_run(baseline_run_id)
    cand = await store.load_run(candidate_run_id)
    base_sec = cand_sec = None
    if baseline_security_run_id is not None and candidate_security_run_id is not None:
        base_sec = await store.load_run(baseline_security_run_id)
        cand_sec = await store.load_run(candidate_security_run_id)
        if base_sec.run.version_id != base.run.version_id or (
            cand_sec.run.version_id != cand.run.version_id
        ):
            raise ConfigError("a security run belongs to a different version than its golden run")

    def side(d: RunData, sec: RunData | None) -> SideInfo:
        return SideInfo(
            git_sha=d.run.git_sha,
            version_id=d.run.version_id,
            model=d.run.model,
            run_id=d.run.run_id,
            security_run_id=sec.run.run_id if sec is not None else None,
            cached=True,
        )

    return await finish(
        cfg=cfg,
        store=store,
        baseline=side(base, base_sec),
        candidate=side(cand, cand_sec),
        base=base,
        cand=cand,
        base_sec=base_sec,
        cand_sec=cand_sec,
        preconditions=[],
        cases=len({r.case_id for r in cand.rows}) or None,
        dataset_id=cand.run.dataset_id,
        judge_fingerprint=cand.run.judge_fingerprint,
        pr_number=pr_number,
        git_sha=git_sha,
    )


def parse_env(pairs: list[str] | None) -> dict[str, str]:
    """`KEY=VALUE` pairs for the candidate's environment (e.g. AGENT_MODEL for a model swap)."""
    out: dict[str, str] = {}
    for pair in pairs or []:
        key, sep, value = pair.partition("=")
        if not sep or not ENV_KEY.fullmatch(key):
            raise ConfigError(f"--candidate-env needs KEY=VALUE with an UPPER_SNAKE key: {pair!r}")
        out[key] = value
    return out
