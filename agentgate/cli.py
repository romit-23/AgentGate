"""`agentgate` command line (PRD 7.9).

- `agentgate run --version HEAD`: score ONE version (the current checkout) and print its metrics.
  Exit codes: 0 completed, 1 budget exceeded or failed, 2 configuration error.
- `agentgate run --baseline <ref> --candidate <ref|path>`: the gate. Scores both versions (the
  baseline from cache when possible), compares them and prints the PR report (markdown, stdout).
- `agentgate compare --baseline-run <id> --candidate-run <id>`: the gate on two stored runs.
  Gate exit codes: 0 pass (warnings included), 1 block, 2 no verdict or configuration error.
- `agentgate _score` (hidden): the worker that scores one version for the gate.
"""

from __future__ import annotations

import os

# Before anything imports litellm: use the price map bundled with the pinned version instead of
# downloading one on import, so eval cost numbers are reproducible.
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

import asyncio  # noqa: E402
import importlib  # noqa: E402
import logging  # noqa: E402
import sys  # noqa: E402
import uuid  # noqa: E402
from collections.abc import AsyncIterator, Callable  # noqa: E402
from contextlib import AbstractAsyncContextManager, asynccontextmanager  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

import typer  # noqa: E402
from rich.console import Console  # noqa: E402
from rich.progress import BarColumn, MofNCompleteColumn, Progress, TextColumn  # noqa: E402
from rich.table import Table  # noqa: E402

from agentgate.adapters.base import AgentAdapter, AgentVersion, Case  # noqa: E402
from agentgate.cache import estimate_cost, lookup_baseline  # noqa: E402
from agentgate.config import ConfigError, GateConfig, assert_judge_differs, load_config  # noqa: E402
from agentgate.gate.data import WorkerResult  # noqa: E402
from agentgate.gate.orchestrate import (  # noqa: E402
    Materializer,
    ScoreWorker,
    compare_stored,
    parse_env,
    run_gate,
    subprocess_worker,
)
from agentgate.gate.versions import materialize  # noqa: E402
from agentgate.provenance import git_sha, read_dataset  # noqa: E402
from agentgate.reporters.json_report import GateReport, render_json  # noqa: E402
from agentgate.reporters.markdown import render_markdown  # noqa: E402
from agentgate.runner import EvalRunner, RunSummary  # noqa: E402
from agentgate.scorers.aggregate import MetricValue  # noqa: E402
from agentgate.scorers.judge import Judge, build_judge  # noqa: E402
from agentgate.scorers.rubrics import judge_fingerprint  # noqa: E402
from agentgate.settings import GateSettings, provider_api_key  # noqa: E402
from agentgate.store import (  # noqa: E402
    CacheKey,
    EvalStore,
    GateStore,
    RunHeader,
    ensure_schema,
    open_store,
)

app = typer.Typer(
    add_completion=False, no_args_is_help=True, help="AgentGate: release gate for LLM agents."
)


@app.callback()
def main() -> None:
    """AgentGate: release gate for LLM agents."""


# --- seams (tests replace these) --------------------------------------------------------------


def adapter_factory(cls: type[Any], *, pool_max_size: int) -> AgentAdapter:
    adapter = cls(pool_max_size=pool_max_size)
    if not isinstance(adapter, AgentAdapter):
        raise ConfigError(f"{cls.__name__} does not implement the AgentAdapter protocol")
    return adapter


def judge_factory(**kwargs: Any) -> Judge:
    return build_judge(**kwargs)


@asynccontextmanager
async def store_factory(database_url: str) -> AsyncIterator[EvalStore]:
    async with open_store(database_url) as store:
        await ensure_schema(store)
        yield store


@asynccontextmanager
async def gate_store_factory(database_url: str) -> AsyncIterator[GateStore]:
    async with open_store(database_url) as store:
        await ensure_schema(store)
        yield store


settings_factory: Callable[[], GateSettings] = GateSettings
score_worker: ScoreWorker = subprocess_worker
materialize_refs: Materializer = materialize

GATE_EXIT = {"pass": 0, "warn": 0, "block": 1, "no_verdict": 2}


# --- helpers ----------------------------------------------------------------------------------


def _import_adapter(path: str) -> type[Any]:
    module_name, _, attr = path.partition(":")
    try:
        module = importlib.import_module(module_name)
        cls = getattr(module, attr)
    except (ImportError, AttributeError) as exc:
        raise ConfigError(f"cannot import adapter {path!r} ({type(exc).__name__})") from None
    if not isinstance(cls, type):
        raise ConfigError(f"adapter {path!r} is not a class")
    return cls


def _fmt(m: MetricValue, digits: int = 2) -> str:
    return "—" if m.value is None else f"{m.value:.{digits}f}"


def _print_report(
    console: Console, cfg: GateConfig, summary: RunSummary, header: RunHeader
) -> None:
    m = summary.metrics
    k = cfg.scoring.retrieval_k
    table = Table(title=None)
    table.add_column("metric")
    table.add_column("value", justify="right")
    table.add_column("n", justify="right")
    table.add_row("answer_correctness", _fmt(m.answer_correctness), str(m.answer_correctness.n))
    table.add_row("groundedness", _fmt(m.groundedness), str(m.groundedness.n))
    table.add_row(
        "tool_selection_accuracy", _fmt(m.tool_selection_accuracy), str(m.tool_selection_accuracy.n)
    )
    table.add_row(
        f"retrieval_recall_at_{k}", _fmt(m.retrieval_recall_at_k), str(m.retrieval_recall_at_k.n)
    )
    table.add_row("refusal_correctness", _fmt(m.refusal_correctness), str(m.refusal_correctness.n))
    table.add_row("latency_p95 (s)", _fmt(m.latency_p95_s, 1), str(m.latency_p95_s.n))
    table.add_row("cost_per_success ($)", _fmt(m.cost_per_success, 4), f"{m.cost_per_success.n} ok")
    table.add_row("infra_error_rate", f"{m.infra_error_rate:.1%}", f"{m.infra_errors}/{m.runs}")
    table.add_row(
        "judge_error_rate",
        f"{m.judge_error_rate:.1%}",
        f"{m.judge_errors}/{m.runs - m.infra_errors}",
    )
    table.add_row(
        "cost agent / judge ($)", f"{summary.cost_usd:.4f} / {summary.judge_cost_usd:.4f}", ""
    )
    console.print(table)
    by_cat = " | ".join(
        f"{cat} {'—' if v is None else f'{v:.2f}'}" for cat, v in m.by_category.items()
    )
    console.print(f"answer_correctness by category: {by_cat}")
    skipped = f", {summary.skipped} case-runs skipped (budget)" if summary.skipped else ""
    console.print(f"status: {summary.status}{skipped}  (eval_runs.run_id={header.run_id})")


@dataclass(frozen=True)
class RunPlan:
    """Everything resolved before any agent or DB work: config, cases and provenance."""

    settings: GateSettings
    config: GateConfig
    cases: list[Case]
    dataset_case_count: int
    dataset_hash: str
    git_sha: str
    judge_fingerprint: str
    adapter_cls: type[Any]
    repeats: int
    limit: int | None


def _prepare(
    config_path: Path,
    *,
    repeats: int | None,
    limit: int | None,
    concurrency: int | None,
    git_sha_override: str | None = None,
) -> RunPlan:
    """Synchronous setup (file reads, git): runs before the event loop starts."""
    settings = settings_factory()
    cfg = load_config(config_path, settings=settings)
    if concurrency is not None:
        cfg = cfg.model_copy(
            update={"runner": cfg.runner.model_copy(update={"concurrency": concurrency})}
        )
    ds_hash, all_cases = read_dataset(cfg.dataset)
    return RunPlan(
        settings=settings,
        config=cfg,
        cases=all_cases[:limit] if limit is not None else all_cases,
        dataset_case_count=len(all_cases),
        dataset_hash=ds_hash,
        git_sha=git_sha_override or git_sha(config_path.resolve().parent),
        judge_fingerprint=judge_fingerprint(cfg.judge.model, cfg.judge.version),
        adapter_cls=_import_adapter(cfg.agent.adapter),
        repeats=repeats if repeats is not None else cfg.repeats,
        limit=limit,
    )


def _header(plan: RunPlan, version: AgentVersion) -> RunHeader:
    cfg = plan.config
    return RunHeader(
        run_id=str(uuid.uuid4()),
        version=version,
        dataset_id=plan.dataset_hash,
        dataset_name=f"{cfg.dataset.parent.name}/{cfg.dataset.stem}",
        dataset_path=str(cfg.dataset),
        case_count=plan.dataset_case_count,
        run_case_count=len(plan.cases),
        case_limit=plan.limit,
        judge_model=cfg.judge.model,
        judge_version=cfg.judge.version,
        judge_fingerprint=plan.judge_fingerprint,
        git_sha=plan.git_sha,
        repeats=plan.repeats,
    )


async def _score_version(
    console: Console, plan: RunPlan, adapter: AgentAdapter, ref: str
) -> tuple[RunSummary, RunHeader]:
    cfg = plan.config
    try:
        version = adapter.load_version(ref)
    except ValueError as exc:
        raise ConfigError(str(exc)) from None
    assert_judge_differs(cfg, version.model)  # fail fast: before any case runs
    header = _header(plan, version)
    console.print(
        f"AgentGate run {header.run_id[:8]}  version {version.version_id}  "
        f"dataset {header.dataset_name} (sha256 {plan.dataset_hash[:12]})  "
        f"judge {cfg.judge.model} {cfg.judge.version} (fp {plan.judge_fingerprint})  "
        f"git {plan.git_sha[:12]}"
    )
    judge = judge_factory(
        model=cfg.judge.model,
        judge_version=cfg.judge.version,
        api_key=provider_api_key(plan.settings, cfg.judge.model),
        concurrency=cfg.runner.judge_concurrency,
        timeout_s=cfg.judge.timeout_s,
    )
    store_cm: AbstractAsyncContextManager[EvalStore] = store_factory(
        plan.settings.database_url.get_secret_value()
    )
    async with store_cm as store:
        await store.start_run(header)
        runner = EvalRunner(adapter=adapter, judge=judge, store=store, config=cfg)
        console.print(
            f"running {len(plan.cases)} cases × {plan.repeats} repeat(s) "
            f"(concurrency {cfg.runner.concurrency}, judge {cfg.runner.judge_concurrency})"
        )
        with Progress(
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            console=Console(stderr=True),
            transient=True,
        ) as progress:
            task = progress.add_task("cases", total=len(plan.cases) * plan.repeats)
            summary = await runner.run(
                version=version,
                cases=plan.cases,
                repeats=plan.repeats,
                run_id=header.run_id,
                on_progress=lambda done, _total: progress.update(task, completed=done),
            )
    return summary, header


async def _execute(console: Console, plan: RunPlan, ref: str) -> int:
    adapter = adapter_factory(plan.adapter_cls, pool_max_size=plan.config.runner.concurrency + 1)
    async with adapter:
        summary, header = await _score_version(console, plan, adapter, ref)
    _print_report(console, plan.config, summary, header)
    return 0 if summary.status == "completed" else 1


def _write_reports(report: GateReport, md: Path | None, js: Path | None) -> None:
    for path, text in ((md, render_markdown(report)), (js, render_json(report))):
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text + "\n", encoding="utf-8")


def _emit(report: GateReport, md: Path | None, js: Path | None) -> int:
    typer.echo(render_markdown(report))
    _write_reports(report, md, js)
    return GATE_EXIT[report.verdict.verdict]


def _gate(
    config_path: Path,
    *,
    baseline: str,
    candidate: str,
    repeats: int | None,
    limit: int | None,
    concurrency: int | None,
    use_cache: bool,
    candidate_env: list[str] | None,
    pr_number: int | None,
    report_md: Path | None,
    report_json: Path | None,
) -> int:
    settings = settings_factory()
    cfg = load_config(config_path, settings=settings)
    env = parse_env(candidate_env)
    ds_hash, cases = read_dataset(cfg.dataset)
    absolute_config = config_path.resolve()
    repo = absolute_config.parent

    async def go() -> GateReport:
        async with gate_store_factory(settings.database_url.get_secret_value()) as store:
            return await run_gate(
                cfg=cfg,
                config_path=absolute_config,
                repo=repo,
                baseline_ref=baseline,
                candidate_ref=candidate,
                repeats=repeats if repeats is not None else cfg.repeats,
                limit=limit,
                concurrency=concurrency,
                use_cache=use_cache,
                candidate_env=env,
                pr_number=pr_number,
                cases=len(cases),
                dataset_id=ds_hash,
                judge_fingerprint=judge_fingerprint(cfg.judge.model, cfg.judge.version),
                git_sha=git_sha(repo),
                worker=score_worker,
                store=store,
                materialize_refs=materialize_refs,
                echo=lambda line: typer.echo(line, err=True),
            )

    return _emit(asyncio.run(go()), report_md, report_json)


@app.command("run")
def run(
    version: str | None = typer.Option(
        None, "--version", help="Score ONE version: the current checkout (HEAD)."
    ),
    baseline: str | None = typer.Option(None, "--baseline", help="Gate: baseline git ref."),
    candidate: str | None = typer.Option(
        None, "--candidate", help="Gate: candidate git ref, or a directory ('.' = working tree)."
    ),
    config: Path | None = typer.Option(None, "--config", help="Path to agentgate.yaml."),  # noqa: B008
    repeats: int | None = typer.Option(None, "--repeats", min=1, max=10, help="Override repeats."),
    limit: int | None = typer.Option(None, "--limit", min=1, help="Only the first N cases."),
    concurrency: int | None = typer.Option(None, "--concurrency", min=1, max=32),
    no_cache: bool = typer.Option(False, "--no-cache", help="Gate: always re-score the baseline."),
    candidate_env: list[str] | None = typer.Option(  # noqa: B008
        None, "--candidate-env", help="Gate: KEY=VALUE for the candidate only (repeatable)."
    ),
    report_md: Path | None = typer.Option(None, "--report-md", help="Gate: write the markdown."),  # noqa: B008
    report_json: Path | None = typer.Option(None, "--report-json", help="Gate: write the JSON."),  # noqa: B008
    pr_number: int | None = typer.Option(None, "--pr-number", min=1, help="Gate: PR to record."),
    verbose: bool = typer.Option(False, "--verbose", help="Log progress events to stderr."),
) -> None:
    """Score one version (--version) or gate a candidate against a baseline."""
    logging.basicConfig(level=logging.INFO if verbose else logging.WARNING, stream=sys.stderr)
    console = Console(width=140)
    config_path = config or Path(settings_factory().agentgate_config)
    gate_mode = baseline is not None or candidate is not None
    if (version is None) == (not gate_mode) or (gate_mode and not (baseline and candidate)):
        typer.echo("use either --version or --baseline with --candidate", err=True)
        raise typer.Exit(2)
    try:
        if baseline is not None and candidate is not None:
            code = _gate(
                config_path,
                baseline=baseline,
                candidate=candidate,
                repeats=repeats,
                limit=limit,
                concurrency=concurrency,
                use_cache=not no_cache,
                candidate_env=candidate_env,
                pr_number=pr_number,
                report_md=report_md,
                report_json=report_json,
            )
        else:
            assert version is not None  # noqa: S101 - narrowed by the mode check above
            plan = _prepare(config_path, repeats=repeats, limit=limit, concurrency=concurrency)
            code = asyncio.run(_execute(console, plan, version))
    except ConfigError as exc:
        typer.echo(f"config error: {exc}", err=True)
        raise typer.Exit(2) from None
    raise typer.Exit(code)


@app.command("compare")
def compare(
    baseline_run: str = typer.Option(..., "--baseline-run", help="Stored baseline run id (uuid)."),
    candidate_run: str = typer.Option(
        ..., "--candidate-run", help="Stored candidate run id (uuid)."
    ),
    config: Path | None = typer.Option(None, "--config", help="Path to agentgate.yaml."),  # noqa: B008
    report_md: Path | None = typer.Option(None, "--report-md", help="Write the markdown."),  # noqa: B008
    report_json: Path | None = typer.Option(None, "--report-json", help="Write the JSON."),  # noqa: B008
    pr_number: int | None = typer.Option(None, "--pr-number", min=1, help="PR to record."),
) -> None:
    """Gate two stored runs against each other (no agent or judge calls)."""
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    config_path = config or Path(settings_factory().agentgate_config)
    try:
        settings = settings_factory()
        cfg = load_config(config_path, settings=settings)

        async def go() -> GateReport:
            async with gate_store_factory(settings.database_url.get_secret_value()) as store:
                return await compare_stored(
                    cfg=cfg,
                    baseline_run_id=baseline_run,
                    candidate_run_id=candidate_run,
                    store=store,
                    pr_number=pr_number,
                    git_sha=git_sha(config_path.resolve().parent),
                )

        code = _emit(asyncio.run(go()), report_md, report_json)
    except ConfigError as exc:
        typer.echo(f"config error: {exc}", err=True)
        raise typer.Exit(2) from None
    raise typer.Exit(code)


# --- worker -----------------------------------------------------------------------------------


async def _score_one(console: Console, plan: RunPlan, *, reuse_cached: bool) -> WorkerResult:
    """Score the version importable from sys.path (the worker's --agent-root), or reuse a cached
    run of it. Runs nothing if the cost estimate is over the budget."""
    cfg = plan.config
    adapter = adapter_factory(plan.adapter_cls, pool_max_size=cfg.runner.concurrency + 1)
    async with adapter:
        try:
            version = adapter.load_version("HEAD")
        except ValueError as exc:
            raise ConfigError(str(exc)) from None
        assert_judge_differs(cfg, version.model)
        key = CacheKey(
            version_id=version.version_id,
            dataset_id=plan.dataset_hash,
            judge_fingerprint=plan.judge_fingerprint,
            repeats=plan.repeats,
            case_count=plan.dataset_case_count,
        )
        async with gate_store_factory(plan.settings.database_url.get_secret_value()) as store:
            if reuse_cached and plan.limit is None:
                hit = await lookup_baseline(store, key)
                if hit is not None:
                    return WorkerResult(outcome="cached", run_id=hit, version=version)
            estimate = await estimate_cost(
                store, cfg, key=key, case_runs=len(plan.cases) * plan.repeats
            )
        budget = cfg.budget.max_usd_per_gate_run
        if estimate.total > budget:
            return WorkerResult(
                outcome="over_estimate",
                version=version,
                estimate_usd=estimate.total,
                estimate_source=estimate.source,
            )
        console.print(
            f"estimate ${estimate.total:.2f} ≤ ${budget:.2f} ({estimate.source}): scoring "
            f"{len(plan.cases)} × {plan.repeats}"
        )
        summary, _ = await _score_version(console, plan, adapter, "HEAD")
    return WorkerResult(
        outcome=summary.status,
        run_id=summary.run_id,
        version=version,
        estimate_usd=estimate.total,
        estimate_source=estimate.source,
        cost_usd=summary.cost_usd,
        judge_cost_usd=summary.judge_cost_usd,
    )


def _check_agent_root(plan: RunPlan, agent_root: Path) -> None:
    """The adapter must come from --agent-root, or the wrong version would be scored silently."""
    module = sys.modules.get(plan.adapter_cls.__module__)
    origin = getattr(module, "__file__", None)
    if origin is None or not Path(origin).resolve().is_relative_to(agent_root):
        raise ConfigError(f"adapter was imported from outside --agent-root ({origin})")


@app.command("_score", hidden=True)
def score_worker_command(
    agent_root: Path = typer.Option(..., "--agent-root"),  # noqa: B008
    git_sha_: str = typer.Option(..., "--git-sha"),
    result_file: Path = typer.Option(..., "--result-file"),  # noqa: B008
    config: Path = typer.Option(..., "--config"),  # noqa: B008
    reuse_cached: bool = typer.Option(False, "--reuse-cached"),
    repeats: int | None = typer.Option(None, "--repeats", min=1, max=10),
    limit: int | None = typer.Option(None, "--limit", min=1),
    concurrency: int | None = typer.Option(None, "--concurrency", min=1, max=32),
) -> None:
    """Worker: score the agent under --agent-root and write a WorkerResult (JSON)."""
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    root = agent_root.resolve()
    # Before anything imports the agent package: this version's code must win over the
    # current checkout's (the gate itself is already imported from the current checkout).
    sys.path.insert(0, str(root))
    importlib.invalidate_caches()
    console = Console(stderr=True, width=140)
    try:
        plan = _prepare(
            config,
            repeats=repeats,
            limit=limit,
            concurrency=concurrency,
            git_sha_override=git_sha_,
        )
        _check_agent_root(plan, root)
        result = asyncio.run(_score_one(console, plan, reuse_cached=reuse_cached))
    except ConfigError as exc:
        typer.echo(f"config error: {exc}", err=True)
        raise typer.Exit(2) from None
    result_file.write_text(result.model_dump_json(), encoding="utf-8")
