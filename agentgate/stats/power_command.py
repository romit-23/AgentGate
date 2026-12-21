"""`agentgate power`: how big a regression the gate can catch, from measured variance.

Power = P(the gate blocks | the candidate is truly E worse on a 0-1 metric), simulated with the
gate's own rule and bootstrap (agentgate/stats/power.py), plus the smallest drop blocked with 80%
power (the MDE). No model is called and nothing is written.

Variance source:
- default: the demo bundle (agentgate/demo_bundle), the largest group of golden runs of one
  agent version (5 runs of the same agent, 50 cases x 3 repeats each);
- `--run ID` (repeatable) without a database: those bundled runs;
- `--run ID` with `--database-url` (or DATABASE_URL): those stored runs, read-only (SELECTs only;
  no migration and no schema check).
Thresholds, seed and resamples come from the bundled agentgate.yaml, or `--config`.

Exit codes: 0 done, 2 configuration error.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Callable, Coroutine, Sequence
from pathlib import Path

import numpy as np
import typer

from agentgate.config import RELATIVE_METRICS, ConfigError, GateConfig, GateRule, metric_key
from agentgate.demo import demo_config, load_runs
from agentgate.gate.compare import SECURITY_METRIC
from agentgate.gate.data import RunData
from agentgate.gate.policy import MINUS
from agentgate.stats.power import (
    DEFAULT_POWER,
    FloatArray,
    normal_mde,
    normal_power,
    se_from_pools,
    simulate_power,
)
from agentgate.store import PostgresEvalStore
from agentgate.validation.headtohead import read_only_pool

DEFAULT_DRAWS = 2000


async def load_db_runs(database_url: str, run_ids: list[str]) -> list[RunData]:
    """The stored runs, read-only: no migrations, and every transaction is READ ONLY, so a stray
    write fails instead of changing stored results."""
    async with read_only_pool(database_url) as pool:
        store = PostgresEvalStore(pool)
        return [await store.load_run(run_id) for run_id in run_ids]


# Seam (tests replace it).
db_runs_loader: Callable[[str, list[str]], Coroutine[None, None, list[RunData]]] = load_db_runs


def pools_from_runs(runs: Sequence[RunData], key: str) -> dict[str, FloatArray]:
    """case id -> every measured per-case-run value of `key` across the runs (infra rows and
    unmeasured values left out), sorted by case id."""
    merged: dict[str, list[float]] = defaultdict(list)
    for data in runs:
        for case, values in data.case_values(key).items():
            merged[case].extend(values)
    return {c: np.array(merged[c], dtype=np.float64) for c in sorted(merged) if merged[c]}


def check_runs(runs: Sequence[RunData]) -> None:
    """The runs must measure one agent version on one dataset: pooling different versions would
    count their difference as noise."""
    if not runs:
        raise ConfigError("no runs to read the variance from")
    if len({r.run.dataset_id for r in runs}) > 1:
        raise ConfigError("the runs were scored on different datasets")
    if len({r.run.version_id for r in runs}) > 1:
        raise ConfigError("the runs are of different agent versions: pool runs of one version")


def default_bundle_runs(runs: dict[str, RunData]) -> list[RunData]:
    """The largest group of bundled runs of one (version, dataset), by case-runs."""
    groups: dict[tuple[str, str], list[RunData]] = defaultdict(list)
    for data in runs.values():
        groups[(data.run.version_id, data.run.dataset_id)].append(data)
    best = max(groups.values(), key=lambda g: (sum(len(r.rows) for r in g), len(g)))
    return sorted(best, key=lambda r: r.run.run_id)


def _supported(cfg: GateConfig) -> list[str]:
    return [m for m in cfg.gates if m not in RELATIVE_METRICS and m != SECURITY_METRIC]


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _pct(p: float) -> str:
    return f"{p * 100:.0f}%"


def power(
    effect: float = typer.Option(
        ..., "--effect", min=0.0, help="True drop to detect, on the 0-1 scale (0.10 = 10 points)."
    ),
    cases: int | None = typer.Option(
        None, "--cases", min=2, help="Paired cases per comparison [default: the source's]."
    ),
    repeats: int | None = typer.Option(
        None, "--repeats", min=1, max=50, help="Repeats per case [default: agentgate.yaml's]."
    ),
    metric: str = typer.Option("answer_correctness", "--metric", help="A gated 0-1 metric."),
    threshold: float | None = typer.Option(
        None, "--threshold", min=0.0, help="max_regression [default: agentgate.yaml's]."
    ),
    target: float = typer.Option(
        DEFAULT_POWER, "--power", min=0.5, max=0.99, help="Power for the smallest drop."
    ),
    run: list[str] | None = typer.Option(  # noqa: B008
        None, "--run", help="Golden run id of ONE version (repeatable) [default: demo bundle]."
    ),
    database_url: str | None = typer.Option(
        None,
        "--database-url",
        envvar="DATABASE_URL",
        show_envvar=True,
        help="Read --run ids from this database (read-only).",
    ),
    config: Path | None = typer.Option(  # noqa: B008
        None, "--config", help="agentgate.yaml for thresholds and stats [default: the bundle's]."
    ),
    draws: int = typer.Option(DEFAULT_DRAWS, "--draws", min=100, help="Simulated comparisons."),
    resamples: int | None = typer.Option(
        None, "--resamples", min=1000, help="Bootstrap resamples [default: agentgate.yaml's]."
    ),
    seed: int | None = typer.Option(None, "--seed", help="[default: agentgate.yaml's]."),
) -> None:
    """How likely the gate is to block a true drop of --effect, and the smallest drop it blocks
    with 80% power, from measured run-to-run variance. No model calls, nothing written."""
    try:
        cfg = demo_config(config) if config is not None else demo_config()
        supported = _supported(cfg)
        if metric not in supported:
            raise ConfigError(
                f"{metric} is not a gated 0-1 metric (supported: {', '.join(supported)})"
            )
        if run and database_url:
            runs = asyncio.run(db_runs_loader(database_url, list(run)))
            source = "the database"
        elif run:
            bundle = load_runs()
            missing = [r for r in run if r not in bundle]
            if missing:
                raise ConfigError(f"run(s) not in the demo bundle: {', '.join(missing)}")
            runs = [bundle[r] for r in run]
            source = "the demo bundle"
        else:
            runs = default_bundle_runs(load_runs())
            source = "the demo bundle"
        check_runs(runs)
        pools = pools_from_runs(runs, metric_key(metric))
        if len(pools) < 2:
            raise ConfigError(f"the runs measure {metric} on fewer than 2 cases")
    except ConfigError as exc:
        typer.echo(f"config error: {exc}", err=True)
        raise typer.Exit(2) from None

    rules: dict[str, GateRule] = {str(name): r for name, r in cfg.gates.items()}
    rule = rules[metric]
    t = threshold if threshold is not None else (rule.max_regression or 0.0)
    n = cases if cases is not None else len(pools)
    k = repeats if repeats is not None else cfg.repeats
    b = resamples if resamples is not None else cfg.stats.resamples
    s = seed if seed is not None else cfg.stats.seed
    conf = cfg.stats.confidence
    head = runs[0].run
    case_runs = sum(len(p) for p in pools.values())

    lines = [
        f"## AgentGate power: {metric}",
        "",
        f"Rule: block when Δ < {MINUS}{t:.2f} and the {conf:.0%} CI excludes 0.",
        f"Inputs: {n} cases x {k} repeats per side; variance from {source}: "
        f"{_plural(len(runs), 'run')} of version {head.version_id[:8]} ({head.model}), "
        f"{len(pools)} cases measured, {case_runs} case-runs; "
        f"{draws} draws x {b} resamples, seed {s}.",
        "",
    ]
    if rule.warn_only:
        lines += [
            f"{metric} is warn-only in this config: it never blocks. The numbers below are the "
            "chances that it is flagged as a significant regression (a warning).",
            "",
        ]
    minimum = cfg.policy.min_paired_cases
    if n < minimum:
        lines += [
            f"Power at a true drop of {effect:.2f}: 0%",
            f"Smallest drop blocked with {_pct(target)} power: none: fewer than "
            f"min_paired_cases = {minimum} cases, so the gate skips the metric.",
        ]
    else:
        pool_list = list(pools.values())
        sim = simulate_power(
            pool_list,
            cases=n,
            repeats=k,
            threshold=t,
            draws=draws,
            resamples=b,
            seed=s,
            confidence=conf,
        )
        se = se_from_pools(pool_list, cases=n, repeats=k)
        p = sim.power(effect)
        mc = sim.monte_carlo_error(effect)
        lines += [
            f"Power at a true drop of {effect:.2f}: {_pct(p)} "
            f"(±{mc * 100:.1f} pts Monte Carlo; normal approximation "
            f"{_pct(normal_power(effect, se=se, threshold=t, confidence=conf))})",
            f"Smallest drop blocked with {_pct(target)} power: {sim.mde(target):.3f} "
            f"(normal approximation "
            f"{normal_mde(se=se, threshold=t, power=target, confidence=conf):.3f})",
            f"Blocks with no true change (false blocks): {sim.power(0.0) * 100:.1f}%",
        ]
    lines += [
        "",
        "Limits:",
        f"- The variance comes from one agent's runs (version {head.version_id[:8]}, "
        f"{head.model}, judge {head.judge_fingerprint[:12]}, dataset {head.dataset_id[:12]}). "
        "Another agent, judge or dataset has its own variance.",
        "- It assumes the drop is the same on every case. A drop concentrated on a few cases "
        "varies more between cases, so the real power is lower.",
        "- Repeats are pooled across runs: day-to-day drift of the metric is not modelled.",
        "- More cases than measured assumes new cases resemble the measured ones.",
    ]
    typer.echo("\n".join(lines))


def register(app: typer.Typer) -> None:
    app.command("power")(power)
