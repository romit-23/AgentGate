"""`agentgate edge-test`: four gates replayed head to head on the same stored runs (v0.3.0, A1).

Is the paired bootstrap worth it? Every gate below sees exactly the same pairs of stored runs of
one unchanged version (A/A), so any block is a false block, and the same pairs with a regression
injected into the candidate's per-case scores, so a block there is a catch.

The gates, per blocking quality metric (threshold t from agentgate.yaml):
1. `threshold`: block when the mean Δ is worse than −t. No interval.
2. `any_drop`: block when the mean Δ is below 0. No threshold, no interval.
3. `policy`: the product's rule (agentgate/gate/policy.py): Δ worse than −t AND the 95% CI
   excludes 0. Computed with the product's own bootstrap and `decide_metric`, and checked against
   `compare_runs` on every A/A pair.
4. `policy_holm`: (3), and the metric's bootstrap p-value also survives Holm's step-down across
   the blocking quality metrics. A measurement only: the product's policy is unchanged.

Read only: no model is called, the database is opened read-only, nothing is written to it.
"""

from __future__ import annotations

import asyncio
import itertools
import os
from collections.abc import AsyncIterator, Callable, Coroutine, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from statistics import fmean, pstdev
from typing import Any, Literal

import numpy as np
import psycopg
import typer
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel

from agentgate.adapters.base import Case
from agentgate.config import RELATIVE_METRICS, ConfigError, GateConfig, GateRule, load_config
from agentgate.config import metric_key as config_metric_key
from agentgate.gate.aa import RunPair, pair_verdicts, upper_bound
from agentgate.gate.compare import SECURITY_METRIC, Comparison, MetricComparison, compare_runs
from agentgate.gate.data import RunData
from agentgate.gate.policy import EPS, MINUS, decide_metric, stale_baseline
from agentgate.provenance import git_sha, read_dataset
from agentgate.scorers.rubrics import judge_fingerprint
from agentgate.settings import GateSettings
from agentgate.stats.bootstrap import FloatArray, IndexArray, paired_mean_delta, resample_indices
from agentgate.store import POOL_TIMEOUT_S, PostgresEvalStore

GateName = Literal["threshold", "any_drop", "policy", "policy_holm"]
GATES: tuple[GateName, ...] = ("threshold", "any_drop", "policy", "policy_holm")
GATE_LABELS: dict[GateName, str] = {
    "threshold": "(1) threshold only",
    "any_drop": "(2) any drop",
    "policy": "(3) current policy",
    "policy_holm": "(4) policy + Holm",
}
GATE_RULES: dict[GateName, str] = {
    "threshold": "the mean Δ is worse than the metric's threshold (no interval)",
    "any_drop": "the mean Δ is below 0 (no threshold, no interval)",
    "policy": "Δ is worse than the threshold AND the 95% CI excludes 0 (what the product does)",
    "policy_holm": (
        "(3), and the metric's bootstrap p-value survives Holm's step-down across the "
        "blocking quality metrics (measured here, not in the product)"
    ),
}
TIME_GATES: tuple[GateName, ...] = ("threshold", "any_drop", "policy")
INJECT_METRICS = ("answer_correctness", "tool_selection_accuracy")
DEFAULT_SIZES = (0.02, 0.05, 0.08, 0.10)
DEFAULT_DRAWS = 1000
DEFAULT_SEED = 20261213
DB_ENV = "AGENTGATE_DATABASE_URL"
OPEN_TIMEOUT_S = 5.0
SourceName = Literal["database", "bundle"]
Sample = Literal["ordered", "sequential", "disjoint"]

# Seams (tests replace these).
settings_factory: Callable[[], GateSettings] = GateSettings


# --- pairs ----------------------------------------------------------------------------------------


def ordered_pairs(n: int) -> list[tuple[int, int]]:
    """Every (baseline, candidate) ordered pair of n runs. They share runs: not independent."""
    return list(itertools.permutations(range(n), 2))


def sequential_pairs(n: int) -> list[tuple[int, int]]:
    """The A/A trials as `aa-test` ran them: each baseline is the previous candidate."""
    return [(i, i + 1) for i in range(n - 1)]


def disjoint_pairs(n: int) -> list[tuple[int, int]]:
    """Pairs that share no run: (0, 1), (2, 3), ... in finish order."""
    return [(i, i + 1) for i in range(0, n - 1, 2)]


# --- statistics -----------------------------------------------------------------------------------


def bootstrap_p_value(d: FloatArray, idx: IndexArray) -> float:
    """Two-sided bootstrap p-value of mean(d) = 0, from the same resamples as the CI.

    The policy's CI excludes 0 below it about when this is under 1 − confidence."""
    boot = d[idx].mean(axis=1)
    if np.ptp(d) == 0:  # exact, as in paired_mean_delta
        return 1.0 if d[0] == 0 else 0.0
    above = float(np.mean(boot >= 0))
    below = float(np.mean(boot <= 0))
    return min(1.0, 2 * min(above, below))


def holm(p_values: Mapping[str, float], alpha: float) -> set[str]:
    """The hypotheses Holm's step-down rejects at family-wise level alpha."""
    ranked = sorted(p_values.items(), key=lambda kv: (kv[1], kv[0]))
    k = len(ranked)
    rejected: set[str] = set()
    for i, (name, p) in enumerate(ranked):
        if p > alpha / (k - i) + EPS:
            break
        rejected.add(name)
    return rejected


def inject_drop(values: FloatArray, size: float, rng: np.random.Generator) -> FloatArray:
    """A copy of per-case scores whose mean is exactly `size` lower.

    Cases are taken in random order and lowered as far as needed (to 0 if necessary), so the
    regression is concentrated in a few cases, as when some cases start to fail."""
    out = np.array(values, dtype=np.float64, copy=True)
    need = size * len(out)
    for i in rng.permutation(len(out)):
        if need <= 1e-12:
            break
        take = min(float(out[i]), need)
        out[i] -= take
        need -= take
    if need > 1e-9:
        raise ValueError(f"cannot drop {size} from a mean of {float(np.mean(values)):.3f}")
    return out


class MetricTest(BaseModel):
    """One blocking metric on one pair: the product's estimate and CI, plus a p-value."""

    metric: str
    baseline: float | None
    candidate: float | None
    delta: float | None
    ci_low: float | None
    ci_high: float | None
    p_value: float | None
    n: int

    def comparison(self) -> MetricComparison:
        return MetricComparison(
            metric=self.metric,
            kind="absolute",
            baseline=self.baseline,
            candidate=self.candidate,
            delta=self.delta,
            ci_low=self.ci_low,
            ci_high=self.ci_high,
            n_cases=self.n,
        )


def _gates(cfg: GateConfig) -> dict[str, GateRule]:
    return {str(k): v for k, v in cfg.gates.items()}


def blocking_metrics(cfg: GateConfig) -> list[str]:
    """Gated 0-1 golden metrics that can block (not warn-only, not security, not time)."""
    return [
        name
        for name, rule in _gates(cfg).items()
        if name not in RELATIVE_METRICS
        and name != SECURITY_METRIC
        and not rule.warn_only
        and rule.max_regression is not None
    ]


def time_metrics(cfg: GateConfig) -> list[str]:
    return [name for name in _gates(cfg) if name in RELATIVE_METRICS]


def paired_values(base: RunData, cand: RunData, metric: str) -> tuple[FloatArray, FloatArray]:
    """Per-case means of the cases measured on both sides, as compare_runs pairs them."""
    key = config_metric_key(metric)
    b, c = base.case_means(key), cand.case_means(key)
    ids = sorted(set(b) & set(c))
    return (
        np.array([b[i] for i in ids], dtype=np.float64),
        np.array([c[i] for i in ids], dtype=np.float64),
    )


IndexCache = dict[int, IndexArray]


def _indices(n: int, cfg: GateConfig, cache: IndexCache) -> IndexArray:
    # The product's matrix: one seeded (resamples, n) draw per case count.
    if n not in cache:
        cache[n] = resample_indices(n, resamples=cfg.stats.resamples, seed=cfg.stats.seed)
    return cache[n]


def metric_test(
    metric: str, bv: FloatArray, cv: FloatArray, cfg: GateConfig, cache: IndexCache
) -> MetricTest:
    n = len(bv)
    if n == 0:
        return MetricTest(
            metric=metric,
            baseline=None,
            candidate=None,
            delta=None,
            ci_low=None,
            ci_high=None,
            p_value=None,
            n=0,
        )
    low = high = p = None
    if n >= cfg.policy.min_paired_cases:
        idx = _indices(n, cfg, cache)
        iv = paired_mean_delta(bv, cv, idx, confidence=cfg.stats.confidence)
        low, high = iv.low, iv.high
        p = bootstrap_p_value(cv - bv, idx)
    return MetricTest(
        metric=metric,
        baseline=float(bv.mean()),
        candidate=float(cv.mean()),
        delta=float(cv.mean() - bv.mean()),
        ci_low=low,
        ci_high=high,
        p_value=p,
        n=n,
    )


def pair_tests(
    base: RunData, cand: RunData, cfg: GateConfig, cache: IndexCache
) -> dict[str, MetricTest]:
    return {
        m: metric_test(m, *paired_values(base, cand, m), cfg, cache) for m in blocking_metrics(cfg)
    }


def blocked_by(tests: Mapping[str, MetricTest], cfg: GateConfig) -> dict[GateName, set[str]]:
    """The metrics each gate blocks on. A metric without a CI is skipped by every gate."""
    gates = _gates(cfg)
    out: dict[GateName, set[str]] = {g: set() for g in GATES}
    for name, t in tests.items():
        if t.delta is None or t.ci_low is None or t.ci_high is None:
            continue
        rule = gates[name]
        limit = rule.max_regression or 0.0
        if t.delta < -limit - EPS:
            out["threshold"].add(name)
        if t.delta < -EPS:
            out["any_drop"].add(name)
        if decide_metric(t.comparison(), rule).verdict == "block":
            out["policy"].add(name)
    p_values = {m: t.p_value for m, t in tests.items() if t.p_value is not None}
    out["policy_holm"] = out["policy"] & holm(p_values, 1 - cfg.stats.confidence)
    return out


# --- picking the runs -----------------------------------------------------------------------------


def _finished(r: RunData) -> datetime:
    assert r.run.finished_at is not None  # noqa: S101 - filtered by _usable
    return datetime.fromisoformat(r.run.finished_at)


def _usable(r: RunData) -> bool:
    return (
        r.run.status == "completed" and r.run.case_limit is None and r.run.finished_at is not None
    )


def select_runs(
    runs: Iterable[RunData],
    *,
    dataset_id: str,
    security_dataset_id: str | None,
    judge_fingerprint: str,
    version: str | None,
) -> tuple[str, list[RunPair]]:
    """The A/A runs: complete, full golden runs of one version (the one with the most, unless a
    version prefix is given), in finish order, each with the security run scored right after."""
    every = [r for r in runs if _usable(r)]
    by_version: dict[str, list[RunData]] = {}
    for r in every:
        if (
            r.run.dataset_id == dataset_id
            and r.run.judge_fingerprint == judge_fingerprint
            and (version is None or r.run.version_id.startswith(version))
        ):
            by_version.setdefault(r.run.version_id, []).append(r)
    if not by_version:
        raise ConfigError("need at least 2 complete golden runs of one version; found none")
    chosen = max(by_version, key=lambda v: (len(by_version[v]), max(map(_finished, by_version[v]))))
    golden = sorted(by_version[chosen], key=_finished)
    if len(golden) < 2:
        raise ConfigError(
            f"need at least 2 complete golden runs of one version; found {len(golden)}"
        )
    security = sorted(
        (
            r
            for r in every
            if security_dataset_id is not None
            and r.run.dataset_id == security_dataset_id
            and r.run.version_id == chosen
        ),
        key=_finished,
    )
    pairs = []
    for i, g in enumerate(golden):
        start = _finished(g)
        end = _finished(golden[i + 1]) if i + 1 < len(golden) else None
        sec = next(
            (s for s in security if start <= _finished(s) and (end is None or _finished(s) < end)),
            None,
        )
        pairs.append(RunPair(g, sec))
    return chosen, pairs


# --- the report -----------------------------------------------------------------------------------


class SourceInfo(BaseModel):
    name: SourceName
    note: str


class RunRef(BaseModel):
    golden_run_id: str
    security_run_id: str | None
    finished_at: str | None


class SampleRow(BaseModel):
    sample: Sample
    pairs: int
    note: str
    blocked: dict[GateName, int]
    bound: dict[GateName, float | None]  # 95% upper bound; None where pairs aren't independent


class MetricAA(BaseModel):
    metric: str
    threshold: float
    mean_delta: float
    sd_delta: float
    worst_delta: float
    blocked: dict[GateName, int]  # over the ordered pairs


class CatchCell(BaseModel):
    metric: str
    size: float
    draws: int
    mean_delta: float  # observed Δ after the injection, averaged over the draws
    caught: dict[GateName, float]  # share of draws blocked on the injected metric


class TimeRow(BaseModel):
    metric: str
    threshold: float
    pairs: int
    fresh_pairs: int  # finished within the metric's max_baseline_age_hours
    blocked: dict[GateName, int]  # ADR 0010 applied to every gate
    held_by_age: int  # significant rises the age rule turned into warnings


class HeadToHeadReport(BaseModel):
    source: SourceInfo
    version_id: str
    dataset_id: str
    judge_fingerprint: str
    git_sha: str
    repeats: int
    cases: int
    resamples: int
    confidence: float
    stats_seed: int
    seed: int
    draws: int
    sizes: list[float]
    blocking_metrics: list[str]
    runs: list[RunRef]
    samples: list[SampleRow]
    metrics_aa: list[MetricAA]
    catch: list[CatchCell]
    time: list[TimeRow]
    cross_check: tuple[int, int]  # (gate 3 == compare_runs + decide_metric, pairs)
    product_pairs: dict[str, int] | None  # the full gate verdict (security included) per pair


def _sample_rows(
    n: int, blocks: Mapping[tuple[int, int], Mapping[GateName, set[str]]]
) -> list[SampleRow]:
    specs: list[tuple[Sample, list[tuple[int, int]], str]] = [
        (
            "ordered",
            ordered_pairs(n),
            f"not independent: each run is in {2 * (n - 1)} of them; no bound",
        ),
        (
            "sequential",
            sequential_pairs(n),
            "the aa-test trials: neighbours share a run, so the bound is optimistic",
        ),
        ("disjoint", disjoint_pairs(n), "share no run: the honest sample"),
    ]
    rows = []
    for name, pairs, note in specs:
        blocked = {g: sum(bool(blocks[p][g]) for p in pairs) for g in GATES}
        bound: dict[GateName, float | None] = {
            g: None if name == "ordered" else upper_bound(blocked[g], len(pairs)) for g in GATES
        }
        rows.append(
            SampleRow(sample=name, pairs=len(pairs), note=note, blocked=blocked, bound=bound)
        )
    return rows


def _time_rows(cfg: GateConfig, cmps: Sequence[Comparison]) -> list[TimeRow]:
    gates = _gates(cfg)
    rows = []
    for name in time_metrics(cfg):
        rule = gates[name]
        limit = rule.max_relative_increase or 0.0
        ageless = rule.model_copy(update={"max_baseline_age_hours": None})
        blocked = dict.fromkeys(TIME_GATES, 0)
        pairs = fresh = held = 0
        for cmp in cmps:
            m = next(x for x in cmp.metrics if x.metric == name)
            if m.delta is None or m.ci_low is None or m.ci_high is None:
                continue
            pairs += 1
            stale = stale_baseline(rule, cmp.hours_apart)
            fresh += not stale
            blocked["threshold"] += m.delta > limit + EPS and not stale
            blocked["any_drop"] += m.delta > EPS and not stale
            now = decide_metric(m, rule, hours_apart=cmp.hours_apart).verdict == "block"
            blocked["policy"] += now
            held += not now and decide_metric(m, ageless).verdict == "block"
        rows.append(
            TimeRow(
                metric=name,
                threshold=limit,
                pairs=pairs,
                fresh_pairs=fresh,
                blocked={g: blocked[g] for g in TIME_GATES},
                held_by_age=held,
            )
        )
    return rows


def analyze(
    pairs: Sequence[RunPair],
    cfg: GateConfig,
    *,
    source: SourceInfo,
    sizes: Sequence[float],
    draws: int,
    seed: int,
    git_sha: str,
    suite: list[Case] | None = None,
) -> HeadToHeadReport:
    runs = [p.golden for p in pairs]
    n = len(runs)
    if n < 2:
        raise ConfigError("need at least 2 runs")
    metrics = blocking_metrics(cfg)
    cache: IndexCache = {}
    every = ordered_pairs(n)
    tests = {p: pair_tests(runs[p[0]], runs[p[1]], cfg, cache) for p in every}
    blocks = {p: blocked_by(tests[p], cfg) for p in every}
    cmps = {p: compare_runs(runs[p[0]], runs[p[1]], cfg) for p in every}

    gates = _gates(cfg)
    agree = 0
    for p in every:
        product = {
            m.metric
            for m in cmps[p].metrics
            if m.metric in metrics and decide_metric(m, gates[m.metric]).verdict == "block"
        }
        agree += product == blocks[p]["policy"]

    metrics_aa = []
    for m in metrics:
        deltas = [d for p in every if (d := tests[p][m].delta) is not None]
        metrics_aa.append(
            MetricAA(
                metric=m,
                threshold=gates[m].max_regression or 0.0,
                mean_delta=fmean(deltas),
                sd_delta=pstdev(deltas),
                worst_delta=min(deltas),
                blocked={g: sum(m in blocks[p][g] for p in every) for g in GATES},
            )
        )

    catch = []
    values: dict[tuple[tuple[int, int], str], tuple[FloatArray, FloatArray]] = {}
    for mi, m in enumerate(x for x in INJECT_METRICS if x in metrics):
        for si, size in enumerate(sizes):
            rng = np.random.default_rng([seed, mi, si])
            caught = dict.fromkeys(GATES, 0)
            observed = []
            for _ in range(draws):
                p = every[int(rng.integers(len(every)))]
                if (p, m) not in values:
                    values[(p, m)] = paired_values(runs[p[0]], runs[p[1]], m)
                bv, cv = values[(p, m)]
                injected = metric_test(m, bv, inject_drop(cv, size, rng), cfg, cache)
                observed.append(injected.delta or 0.0)
                hit = blocked_by({**tests[p], m: injected}, cfg)
                for g in GATES:
                    caught[g] += m in hit[g]
            catch.append(
                CatchCell(
                    metric=m,
                    size=size,
                    draws=draws,
                    mean_delta=fmean(observed),
                    caught={g: caught[g] / draws for g in GATES},
                )
            )

    product_pairs = None
    if suite is not None and all(p.security is not None for p in pairs):
        verdicts = pair_verdicts(list(pairs), cfg, suite)
        product_pairs = {
            v: sum(x.verdict == v for x in verdicts) for v in ("pass", "warn", "block")
        }
        product_pairs["no_verdict"] = len(verdicts) - sum(product_pairs.values())

    first = runs[0].run
    return HeadToHeadReport(
        source=source,
        version_id=first.version_id,
        dataset_id=first.dataset_id,
        judge_fingerprint=first.judge_fingerprint,
        git_sha=git_sha,
        repeats=first.repeats,
        cases=len(paired_values(runs[0], runs[1], metrics[0])[0]) if metrics else 0,
        resamples=cfg.stats.resamples,
        confidence=cfg.stats.confidence,
        stats_seed=cfg.stats.seed,
        seed=seed,
        draws=draws,
        sizes=list(sizes),
        blocking_metrics=metrics,
        runs=[
            RunRef(
                golden_run_id=p.golden.run.run_id,
                security_run_id=p.security.run.run_id if p.security else None,
                finished_at=p.golden.run.finished_at,
            )
            for p in pairs
        ],
        samples=_sample_rows(n, blocks),
        metrics_aa=metrics_aa,
        catch=catch,
        time=_time_rows(cfg, [cmps[p] for p in every]),
        cross_check=(agree, len(every)),
        product_pairs=product_pairs,
    )


# --- markdown -------------------------------------------------------------------------------------


def _d(x: float) -> str:
    """`+0.012`, `−0.041` (a real minus sign, as the gate prints)."""
    return f"{x:+.3f}".replace("-", MINUS)


def _pct(x: float) -> str:
    return f"{x:.0%}"


def _block_cell(row: SampleRow, g: GateName) -> str:
    bound = row.bound[g]
    text = f"{row.blocked[g]} of {row.pairs}"
    return text if bound is None or bound >= 1 else f"{text} (≤ {_pct(bound)})"


def _sample_title(row: SampleRow) -> str:
    return {
        "ordered": f"{row.pairs} ordered pairs",
        "sequential": f"{row.pairs} sequential trials",
        "disjoint": f"{row.pairs} disjoint pairs",
    }[row.sample]


def _catch_table(r: HeadToHeadReport, metric: str) -> list[str]:
    cells = [c for c in r.catch if c.metric == metric]
    aa = next(a for a in r.metrics_aa if a.metric == metric)
    ordered = next(s for s in r.samples if s.sample == "ordered").pairs
    head = "| Gate | 0 (A/A) | " + " | ".join(f"−{c.size:.2f}" for c in cells) + " |"
    lines = [head, "|---" * (2 + len(cells)) + "|"]
    for g in GATES:
        row = [_pct(aa.blocked[g] / ordered)] + [_pct(c.caught[g]) for c in cells]
        lines.append(f"| {GATE_LABELS[g]} | " + " | ".join(row) + " |")
    mean = " | ".join(_d(c.mean_delta) for c in cells)
    lines.append(f"| mean observed Δ | {_d(aa.mean_delta)} | {mean} |")
    return lines


def _findings(r: HeadToHeadReport) -> list[str]:
    ordered = next(s for s in r.samples if s.sample == "ordered")
    disjoint = next(s for s in r.samples if s.sample == "disjoint")
    out = []
    for g in GATES:
        out.append(
            f"- {GATE_LABELS[g]}: {ordered.blocked[g]} of {ordered.pairs} ordered A/A pairs "
            f"blocked ({disjoint.blocked[g]} of {disjoint.pairs} disjoint, 95% upper bound "
            f"{_pct(disjoint.bound[g] or 1.0)})."
        )
    for m in sorted({c.metric for c in r.catch}):
        at = {c.size: c for c in r.catch if c.metric == m}
        parts = ", ".join(
            f"−{s:.2f}: " + " / ".join(_pct(at[s].caught[g]) for g in GATES) for s in sorted(at)
        )
        out.append(f"- {m} catch rate, gates (1) / (2) / (3) / (4): {parts}.")
    return out


def render_markdown(r: HeadToHeadReport) -> str:
    n = len(r.runs)
    ordered, sequential, disjoint = (
        next(s for s in r.samples if s.sample == name)
        for name in ("ordered", "sequential", "disjoint")
    )
    lines = [
        "# Head-to-head replay: four gates on the same pairs (`agentgate edge-test`)",
        "",
        f"Source: **{r.source.name}** ({r.source.note}). Version `{r.version_id[:16]}`, "
        f"{n} complete golden runs of the same agent ({r.cases} cases, K={r.repeats}, dataset "
        f"`{r.dataset_id[:12]}`, judge `{r.judge_fingerprint}`), gate git `{r.git_sha[:12]}`. "
        f"Paired bootstrap as in the product: {r.resamples} resamples, seed {r.stats_seed}, "
        f"{r.confidence:.0%} CI. Injections: {r.draws} draws per size and metric, seed "
        f"{r.seed}. No model was called and nothing was written.",
        "",
        "## The gates",
        "",
        "Each gate looks at the blocking quality metrics "
        f"({', '.join(r.blocking_metrics)}) and blocks the pair when any of them trips:",
        "",
        "| Gate | Blocks a metric when |",
        "|---|---|",
        *(f"| {GATE_LABELS[g]} | {GATE_RULES[g]} |" for g in GATES),
        "",
        f"Gate (3) was checked against the product's `compare_runs` + `decide_metric` on every "
        f"ordered pair: identical on {r.cross_check[0]} of {r.cross_check[1]}.",
        "",
        "## False blocks: the same agent on both sides",
        "",
        f"{n} runs give three samples of pairs. The {ordered.pairs} ordered pairs are **not "
        f"independent**: each run appears in {2 * (n - 1)} of them, so they are evidence, not "
        f"trials, and no bound is given. The {sequential.pairs} sequential trials are the "
        f"`aa-test` trials (each baseline is the previous candidate): neighbours share a run, so "
        f"their bound is optimistic. The {disjoint.pairs} disjoint pairs share no run; their "
        "one-sided 95% Clopper-Pearson bound is the honest one, and it is wide.",
        "",
        "| Sample | " + " | ".join(GATE_LABELS[g] for g in GATES) + " |",
        "|---" * (1 + len(GATES)) + "|",
        *(
            f"| {_sample_title(s)} | " + " | ".join(_block_cell(s, g) for g in GATES) + " |"
            for s in r.samples
        ),
        "",
        f"Per metric, over the {ordered.pairs} ordered pairs:",
        "",
        "| Metric | Threshold | Mean Δ | SD of Δ | Worst Δ | "
        + " | ".join(GATE_LABELS[g] for g in GATES)
        + " |",
        "|---" * (5 + len(GATES)) + "|",
        *(
            f"| {a.metric} | −{a.threshold:.2f} | {_d(a.mean_delta)} | {a.sd_delta:.3f} | "
            f"{_d(a.worst_delta)} | " + " | ".join(str(a.blocked[g]) for g in GATES) + " |"
            for a in r.metrics_aa
        ),
        "",
        "## Catches: regressions injected into the candidate",
        "",
        "Each draw takes a random ordered A/A pair and lowers the candidate's per-case scores of "
        "one metric so that its mean drops by exactly the size (cases in random order, each "
        "lowered as far as needed, to 0 if necessary: a few cases break, as in a real "
        "regression). The other metrics keep their A/A values, so Holm still sees all of them. "
        "A catch is a block on the injected metric. The 0 column is the same metric's A/A "
        f"block rate over the {ordered.pairs} ordered pairs. With a 0.05 threshold, −0.05 is "
        "exactly at the threshold and −0.02 is below it: a gate that blocks those is reacting "
        "to the size alone, not to the threshold.",
        "",
    ]
    for m in dict.fromkeys(c.metric for c in r.catch):
        lines += [f"### {m}", "", *_catch_table(r, m), ""]
    lines += [
        "The draws reuse the same pairs, so the rates have less information than their count "
        f"suggests ({r.draws} draws over {ordered.pairs} pairs of {n} runs).",
        "",
        "## Latency and cost (secondary)",
        "",
        "Same ordered pairs, with the ADR 0010 rule applied to every gate: a rise blocks only "
        "when both runs finished within the metric's `max_baseline_age_hours`. Gate (4) is not "
        "computed for these.",
        "",
        "| Metric | Threshold | Pairs | Within the age limit | "
        + " | ".join(GATE_LABELS[g] for g in TIME_GATES)
        + " | Held back by the age rule |",
        "|---" * (5 + len(TIME_GATES)) + "|",
        *(
            f"| {t.metric} | +{t.threshold:.0%} | {t.pairs} | {t.fresh_pairs} | "
            + " | ".join(str(t.blocked[g]) for g in TIME_GATES)
            + f" | {t.held_by_age} |"
            for t in r.time
        ),
        "",
    ]
    if r.product_pairs is not None:
        pp = r.product_pairs
        lines += [
            "The product's full verdict on the same ordered pairs (`pair_verdicts`: every metric, "
            f"hard rules and the security suite): {pp['pass']} pass, {pp['warn']} warn, "
            f"{pp['block']} block, {pp['no_verdict']} no verdict.",
            "",
        ]
    lines += [
        "## Summary",
        "",
        *_findings(r),
        "",
        "## Runs",
        "",
        "| # | Golden run | Security run | Finished |",
        "|---|---|---|---|",
        *(
            f"| {i} | `{x.golden_run_id}` | `{x.security_run_id or 'none'}` | {x.finished_at} |"
            for i, x in enumerate(r.runs)
        ),
    ]
    return "\n".join(lines)


def render_fragment(r: HeadToHeadReport, *, report_link: str | None = None) -> str:
    """A section for docs/benchmarks/RESULTS.md."""
    n = len(r.runs)
    ordered, sequential, disjoint = (
        next(s for s in r.samples if s.sample == name)
        for name in ("ordered", "sequential", "disjoint")
    )
    full = f"Full report: [{report_link}]({report_link}). " if report_link else ""
    metrics = list(dict.fromkeys(c.metric for c in r.catch))
    cell = {(c.metric, c.size): c for c in r.catch}
    lines = [
        "## Head-to-head replay of four gates (v0.3.0)",
        "",
        f"{full}`agentgate edge-test`, source: {r.source.name} ({r.source.note}). "
        f"{n} stored runs of version `{r.version_id[:16]}`, $0 (no model calls).",
        "",
        "| Gate | False blocks: "
        f"{ordered.pairs} ordered pairs (not independent) | {sequential.pairs} sequential trials "
        f"| {disjoint.pairs} disjoint pairs |",
        "|---|---|---|---|",
        *(
            f"| {GATE_LABELS[g]} | "
            + " | ".join(_block_cell(s, g) for s in (ordered, sequential, disjoint))
            + " |"
            for g in GATES
        ),
        "",
        f"Catch rate on injected drops ({' / '.join(metrics)}):",
        "",
        "| Gate | " + " | ".join(f"−{s:.2f}" for s in r.sizes) + " |",
        "|---" * (1 + len(r.sizes)) + "|",
        *(
            f"| {GATE_LABELS[g]} | "
            + " | ".join(" / ".join(_pct(cell[(m, s)].caught[g]) for m in metrics) for s in r.sizes)
            + " |"
            for g in GATES
        ),
        "",
        "Catch rate: share of draws blocked on the metric after its per-case scores were lowered "
        f"by that much ({r.draws} draws each, on random ordered A/A pairs). Bounds are one-sided "
        "95% Clopper-Pearson; the ordered pairs are not independent and get none.",
    ]
    return "\n".join(lines)


# --- loading --------------------------------------------------------------------------------------


def database_url(settings: GateSettings) -> str:
    """AGENTGATE_DATABASE_URL (the CI secret's name) first, then DATABASE_URL / settings."""
    return os.environ.get(DB_ENV) or settings.database_url.get_secret_value()


async def _read_only(conn: AsyncConnection) -> None:
    await conn.set_read_only(True)


@asynccontextmanager
async def read_only_pool(url: str) -> AsyncIterator[AsyncConnectionPool]:
    """A one-connection pool whose transactions are READ ONLY: a stray write fails."""
    pool = AsyncConnectionPool(url, min_size=1, max_size=1, open=False, configure=_read_only)
    try:
        await pool.open(wait=True, timeout=OPEN_TIMEOUT_S)
        yield pool
    finally:
        await pool.close()


def _like_prefix(text: str) -> str:
    """`text` as a literal LIKE prefix (Postgres' default escape character is a backslash)."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


_TOP_VERSION = """
SELECT version_id FROM eval_runs
WHERE dataset_id = %s AND judge_fingerprint = %s AND status = 'completed'
  AND case_limit IS NULL AND finished_at IS NOT NULL AND version_id LIKE %s
GROUP BY version_id
ORDER BY count(*) DESC, max(finished_at) DESC
LIMIT 1
"""
_VERSION_RUNS = """
SELECT run_id::text FROM eval_runs
WHERE version_id = %s AND dataset_id = ANY(%s) AND status = 'completed'
  AND case_limit IS NULL AND finished_at IS NOT NULL
ORDER BY finished_at
"""


async def load_db_runs(
    url: str,
    *,
    dataset_id: str,
    security_dataset_id: str | None,
    judge_fingerprint: str,
    version: str | None,
) -> list[RunData]:
    """The golden and security runs of the version with the most complete golden runs."""
    datasets = [d for d in (dataset_id, security_dataset_id) if d is not None]
    async with read_only_pool(url) as pool:
        async with pool.connection(timeout=POOL_TIMEOUT_S) as conn:
            cur = await conn.execute(
                _TOP_VERSION, (dataset_id, judge_fingerprint, f"{_like_prefix(version or '')}%")
            )
            top = await cur.fetchone()
            if top is None:
                return []
            cur = await conn.execute(_VERSION_RUNS, (top[0], datasets))
            ids = [str(row[0]) for row in await cur.fetchall()]
        store = PostgresEvalStore(pool)
        return [await store.load_run(i) for i in ids]


def _ids(cfg: GateConfig) -> tuple[str, str | None, str]:
    security = read_dataset(cfg.security_suite)[0] if cfg.security_suite is not None else None
    return (
        read_dataset(cfg.dataset)[0],
        security,
        judge_fingerprint(cfg.judge.model, cfg.judge.version),
    )


async def _db_loader(url: str, cfg: GateConfig, version: str | None) -> list[RunData]:
    golden, security, fingerprint = _ids(cfg)
    return await load_db_runs(
        url,
        dataset_id=golden,
        security_dataset_id=security,
        judge_fingerprint=fingerprint,
        version=version,
    )


db_loader: Callable[[str, GateConfig, str | None], Coroutine[Any, Any, list[RunData]]] = _db_loader


# --- the command ----------------------------------------------------------------------------------


def _with_resamples(cfg: GateConfig, resamples: int | None) -> GateConfig:
    if resamples is None:
        return cfg
    return cfg.model_copy(update={"stats": cfg.stats.model_copy(update={"resamples": resamples})})


def edge_test(
    source: str = typer.Option(
        "auto", "--source", help="auto (database, else bundle), db or bundle."
    ),
    version: str | None = typer.Option(
        None, "--version-id", help="Version id prefix (default: the one with the most runs)."
    ),
    draws: int = typer.Option(
        DEFAULT_DRAWS, "--draws", min=10, max=100_000, help="Injections per size and metric."
    ),
    resamples: int | None = typer.Option(
        None,
        "--resamples",
        min=1000,
        max=100_000,
        help="Bootstrap resamples (default: agentgate.yaml).",
    ),
    seed: int = typer.Option(DEFAULT_SEED, "--seed", help="Seed of the injections."),
    sizes: list[float] | None = typer.Option(  # noqa: B008
        None, "--sizes", help="Injected drop (repeatable; default 0.02 0.05 0.08 0.10)."
    ),
    config: Path | None = typer.Option(  # noqa: B008
        None, "--config", help="Path to agentgate.yaml (database source)."
    ),
    report_md: Path | None = typer.Option(None, "--report-md"),  # noqa: B008
    report_json: Path | None = typer.Option(None, "--report-json"),  # noqa: B008
    fragment: Path | None = typer.Option(None, "--fragment", help="RESULTS.md section to write."),  # noqa: B008
) -> None:
    """Replay four gates on stored A/A runs and injected regressions (no model calls, $0)."""
    if source not in ("auto", "db", "bundle"):
        typer.echo("--source must be auto, db or bundle", err=True)
        raise typer.Exit(2)
    if any(not 0 < s < 1 for s in sizes or []):
        typer.echo("--sizes must be between 0 and 1", err=True)
        raise typer.Exit(2)
    settings = settings_factory()
    runs: list[RunData] = []
    info: SourceInfo | None = None
    cfg: GateConfig | None = None
    config_path = (config or Path(settings.agentgate_config)).resolve()
    fallback = ""
    try:
        if source in ("auto", "db"):
            cfg = load_config(config_path, settings=settings)
            env = DB_ENV if os.environ.get(DB_ENV) else "DATABASE_URL"
            try:
                runs = asyncio.run(db_loader(database_url(settings), cfg, version))
            except (OSError, psycopg.Error) as exc:
                if source == "db":
                    typer.echo(f"database unreachable ({type(exc).__name__})", err=True)
                    raise typer.Exit(2) from None
                fallback = f"database unreachable ({type(exc).__name__})"
            else:
                golden, security, fingerprint = _ids(cfg)
                try:
                    chosen, pairs = select_runs(
                        runs,
                        dataset_id=golden,
                        security_dataset_id=security,
                        judge_fingerprint=fingerprint,
                        version=version,
                    )
                    info = SourceInfo(
                        name="database",
                        note=f"the stored runs, read-only through {env}",
                    )
                except ConfigError as exc:
                    if source == "db":
                        raise
                    fallback = f"the database had no usable runs: {exc}"
        if info is None:
            from agentgate.demo import BUNDLE, demo_config, load_runs

            cfg = demo_config()
            golden, security, fingerprint = _ids(cfg)
            chosen, pairs = select_runs(
                load_runs().values(),
                dataset_id=golden,
                security_dataset_id=security,
                judge_fingerprint=fingerprint,
                version=version,
            )
            note = f"`{BUNDLE.name}/runs.json.gz`, the runs shipped with `agentgate demo`"
            info = SourceInfo(name="bundle", note=f"{note}; {fallback}" if fallback else note)
        assert cfg is not None  # noqa: S101 - set on both paths
        cfg = _with_resamples(cfg, resamples)
        suite = read_dataset(cfg.security_suite)[1] if cfg.security_suite is not None else None
        if fallback:
            typer.echo(f"{fallback}: using the demo bundle", err=True)
        typer.echo(f"{len(pairs)} runs of {chosen[:16]} from the {info.name}", err=True)
        report = analyze(
            pairs,
            cfg,
            source=info,
            sizes=sizes or list(DEFAULT_SIZES),
            draws=draws,
            seed=seed,
            git_sha=git_sha(Path.cwd()),
            suite=suite,
        )
    except (ConfigError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    markdown = render_markdown(report)
    typer.echo(markdown)
    if report_md is not None:
        report_md.write_text(markdown + "\n", encoding="utf-8")
    if report_json is not None:
        report_json.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    if fragment is not None:
        link = f"runs/{report_md.name}" if report_md is not None else None
        fragment.write_text(render_fragment(report, report_link=link) + "\n", encoding="utf-8")


def register(app: typer.Typer) -> None:
    app.command("edge-test")(edge_test)
