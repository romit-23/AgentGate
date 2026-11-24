"""`agentgate` command line (PRD 7.9). Milestone 3: `agentgate run --version HEAD`.

Scores ONE agent version on the dataset in agentgate.yaml, stores every result, and prints a
metrics table. Exit codes: 0 completed, 1 budget exceeded or failed, 2 configuration error.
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
from agentgate.config import ConfigError, GateConfig, assert_judge_differs, load_config  # noqa: E402
from agentgate.provenance import git_sha, read_dataset  # noqa: E402
from agentgate.runner import EvalRunner, RunSummary  # noqa: E402
from agentgate.scorers.aggregate import MetricValue  # noqa: E402
from agentgate.scorers.judge import Judge, build_judge  # noqa: E402
from agentgate.scorers.rubrics import judge_fingerprint  # noqa: E402
from agentgate.settings import GateSettings, provider_api_key  # noqa: E402
from agentgate.store import EvalStore, RunHeader, ensure_schema, open_store  # noqa: E402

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


settings_factory: Callable[[], GateSettings] = GateSettings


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
    config_path: Path, *, repeats: int | None, limit: int | None, concurrency: int | None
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
        git_sha=git_sha(config_path.resolve().parent),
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


@app.command("run")
def run(
    version: str = typer.Option(..., "--version", help="Agent version to score (M3: HEAD)."),
    config: Path | None = typer.Option(None, "--config", help="Path to agentgate.yaml."),  # noqa: B008
    repeats: int | None = typer.Option(None, "--repeats", min=1, max=10, help="Override repeats."),
    limit: int | None = typer.Option(None, "--limit", min=1, help="Only the first N cases."),
    concurrency: int | None = typer.Option(None, "--concurrency", min=1, max=32),
    verbose: bool = typer.Option(False, "--verbose", help="Log progress events to stderr."),
) -> None:
    """Score ONE agent version on the dataset and print the metrics table."""
    logging.basicConfig(level=logging.INFO if verbose else logging.WARNING, stream=sys.stderr)
    console = Console(width=140)
    config_path = config or Path(settings_factory().agentgate_config)
    try:
        plan = _prepare(config_path, repeats=repeats, limit=limit, concurrency=concurrency)
        code = asyncio.run(_execute(console, plan, version))
    except ConfigError as exc:
        typer.echo(f"config error: {exc}", err=True)
        raise typer.Exit(2) from None
    raise typer.Exit(code)
