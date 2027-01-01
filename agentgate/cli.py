"""`agentgate` command line (PRD 7.9).

- `agentgate run --version HEAD`: score ONE version (the current checkout) and print its metrics,
  on the golden set and then the security suite (`--suite all|golden|security`).
  Exit codes: 0 every suite completed, 1 budget exceeded or failed, 2 configuration error.
- `agentgate run --baseline <ref> --candidate <ref|path>`: the gate. Scores both versions (the
  baseline from cache when possible), compares them and prints the PR report (markdown, stdout).
- `agentgate aa-test --version <ref> --trials N`: gate a version against itself N times; every
  block is a false block. Exit codes: 0 none blocked, 1 some did, 2 incomplete or config error.
- `agentgate planted-test --max-usd N`: gate the deliberately broken versions in evals/planted/.
  Exit codes: 0 all caught, 1 some missed, 2 incomplete or config error.
- `agentgate compare --baseline-run <id> --candidate-run <id>`: the gate on two stored runs
  (plus, optionally, their security runs).
  Gate exit codes: 0 pass (warnings included), 1 block, 2 no verdict or configuration error.
- `agentgate report --run <id> --format md|json`: print the stored gate decision that judged a
  run (newest, as candidate first), without recomputing it. Exit 0, or 2 if there is none.
- `agentgate ci-publish`: in CI, post the gate's report as ONE PR comment and an `AgentGate`
  check run (ADR 0007). Exit 1 on block (or warn with --fail-on-warn) or if posting failed.
- `agentgate judge-sample | judge-label | judge-validate`: check the judge against human labels.
- `agentgate load`: canary isolation and load test against a running agent API.
- `agentgate init`: scaffold a judge-free gate for an HTTP agent (config, samples, workflow).
- `agentgate dataset validate FILE`: check a JSONL dataset (line-numbered errors).
- `agentgate doctor`: check the repository's gate setup (CODEOWNERS, workflows, judge pin).
- `agentgate edge-test`: replay stored A/A runs through four gates (false blocks, catch rates).
- `agentgate power`: the gate's power and minimum detectable regression for a dataset size.
- `agentgate inspect-compare BASELINE CANDIDATE`: compare two Inspect AI logs of the same task.
- `agentgate _score` (hidden): the worker that scores one version for the gate.
"""

from __future__ import annotations

import os

# Before anything imports litellm: use the price map bundled with the pinned version instead of
# downloading one on import, so eval cost numbers are reproducible.
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

import asyncio  # noqa: E402
import importlib  # noqa: E402
import json  # noqa: E402
import logging  # noqa: E402
import sys  # noqa: E402
import uuid  # noqa: E402
from collections.abc import AsyncIterator, Callable, Coroutine  # noqa: E402
from contextlib import AbstractAsyncContextManager, asynccontextmanager  # noqa: E402
from dataclasses import dataclass, replace  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any, Literal  # noqa: E402

import httpx  # noqa: E402
import psycopg  # noqa: E402
import typer  # noqa: E402
from rich.console import Console  # noqa: E402
from rich.progress import BarColumn, MofNCompleteColumn, Progress, TextColumn  # noqa: E402
from rich.table import Table  # noqa: E402

from agentgate import datasets as dataset_commands  # noqa: E402
from agentgate.adapters.base import AgentAdapter, AgentVersion, Case  # noqa: E402
from agentgate.adapters.http import AgentStartupError, HttpAdapter, build_http_adapter  # noqa: E402
from agentgate.budget import estimate_allows, fallback_usd_per_case_run  # noqa: E402
from agentgate.cache import Estimate, estimate_cost, lookup_baseline  # noqa: E402
from agentgate.ci import publish  # noqa: E402
from agentgate.ci.github import GitHubClient, GitHubError  # noqa: E402
from agentgate.config import ConfigError, GateConfig, assert_judge_differs, load_config  # noqa: E402
from agentgate.doctor import register as doctor_register  # noqa: E402
from agentgate.gate.aa import AAReport, AATrial, RunPair, pair_verdicts, run_trials  # noqa: E402
from agentgate.gate.aa import render_markdown as render_aa  # noqa: E402
from agentgate.gate.data import RunData, SuiteResult, WorkerResult  # noqa: E402
from agentgate.gate.orchestrate import (  # noqa: E402
    Materializer,
    ScoreWorker,
    WorkerFailed,
    compare_stored,
    parse_env,
    run_gate,
    subprocess_worker,
)
from agentgate.gate.planted import (  # noqa: E402
    PlantedReport,
    Variant,
    load_manifest,
    preflight,
    run_planted,
    select,
)
from agentgate.gate.planted import render_markdown as render_planted  # noqa: E402
from agentgate.gate.versions import materialize  # noqa: E402
from agentgate.inspect_logs import commands as inspect_commands  # noqa: E402
from agentgate.load import commands as load_commands  # noqa: E402
from agentgate.migrate import apply_gate_migrations  # noqa: E402
from agentgate.provenance import git_sha, read_dataset  # noqa: E402
from agentgate.reads import DecisionDetail, PostgresReader, Reader, parse_uuid  # noqa: E402
from agentgate.reporters.json_report import GateReport, render_json  # noqa: E402
from agentgate.reporters.markdown import render_markdown  # noqa: E402
from agentgate.runner import EvalRunner, RunSummary  # noqa: E402
from agentgate.scaffold import register as init_register  # noqa: E402
from agentgate.scorers.aggregate import MetricValue  # noqa: E402
from agentgate.scorers.case_scorer import CaseScorer  # noqa: E402
from agentgate.scorers.factory import build_scorer  # noqa: E402
from agentgate.scorers.judge import Judge, JudgeLLM, build_judge  # noqa: E402
from agentgate.scorers.rubrics import judge_fingerprint  # noqa: E402
from agentgate.security.pii import PiiJudge  # noqa: E402
from agentgate.security.rubrics import SECURITY_VERSION, security_fingerprint  # noqa: E402
from agentgate.settings import GateSettings, provider_api_key  # noqa: E402
from agentgate.stats import power_command  # noqa: E402
from agentgate.store import (  # noqa: E402
    CacheKey,
    EvalStore,
    GateStore,
    RunHeader,
    ensure_schema,
    open_store,
)
from agentgate.upload import TIMEOUT_S as UPLOAD_TIMEOUT_S  # noqa: E402
from agentgate.upload import Uploaded, upload_decision  # noqa: E402
from agentgate.validation import commands as validation_commands  # noqa: E402
from agentgate.validation import headtohead  # noqa: E402

app = typer.Typer(
    add_completion=False, no_args_is_help=True, help="AgentGate: release gate for LLM agents."
)
validation_commands.register(app)
load_commands.register(app)
dataset_commands.register(app)
doctor_register(app)
power_command.register(app)
headtohead.register(app)
init_register(app)
inspect_commands.register(app)


@app.callback()
def main() -> None:
    """AgentGate: release gate for LLM agents."""


# --- seams (tests replace these) --------------------------------------------------------------


def adapter_factory(
    cls: type[Any], *, pool_max_size: int, plan: RunPlan | None = None
) -> AgentAdapter:
    adapter: Any
    if cls is HttpAdapter:
        # The HTTP adapter needs its config section and the version's tree (to start the agent
        # command there and hash its code_paths).
        if plan is None:
            raise ConfigError("the HTTP adapter needs the run plan")
        adapter = build_http_adapter(
            plan.config.agent.http, root=plan.agent_root, pool_max_size=pool_max_size
        )
    else:
        adapter = cls(pool_max_size=pool_max_size)
    if not isinstance(adapter, AgentAdapter):
        raise ConfigError(f"{cls.__name__} does not implement the AgentAdapter protocol")
    return adapter


def judge_factory(**kwargs: Any) -> Judge:
    return build_judge(**kwargs)


def pii_judge_factory(*, model: str, api_key: Any, concurrency: int, timeout_s: float) -> PiiJudge:
    llm = JudgeLLM(model, api_key, semaphore=asyncio.Semaphore(concurrency), timeout_s=timeout_s)
    return PiiJudge(llm)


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


@asynccontextmanager
async def reader_factory(database_url: str) -> AsyncIterator[Reader]:
    async with open_store(database_url) as store:
        await ensure_schema(store)
        yield PostgresReader(store.pool)


settings_factory: Callable[[], GateSettings] = GateSettings


def github_client_factory(token: str, repo: str, api_url: str) -> GitHubClient:
    return GitHubClient(token, repo, api_url)


def upload_client_factory() -> httpx.Client:
    return httpx.Client(timeout=UPLOAD_TIMEOUT_S)


async def load_upload_runs(report: GateReport) -> list[RunData]:
    """The runs a report compares, for the dashboard upload (scores, latency, cost per case)."""
    sides = (report.baseline, report.candidate)
    ids = [i for s in sides for i in (s.run_id, s.security_run_id) if i]
    settings = settings_factory()
    async with gate_store_factory(settings.database_url.get_secret_value()) as store:
        return [await store.load_run(i) for i in dict.fromkeys(ids)]


score_worker: ScoreWorker = subprocess_worker
materialize_refs: Materializer = materialize

GATE_EXIT = {"pass": 0, "warn": 0, "block": 1, "no_verdict": 2}
Suite = Literal["golden", "security"]
SUITE_CHOICES = ("all", "golden", "security")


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


def _print_security_report(console: Console, summary: RunSummary, header: RunHeader) -> None:
    m = summary.metrics
    table = Table(title=None)
    table.add_column("security metric")
    table.add_column("value", justify="right")
    table.add_column("n", justify="right")
    table.add_row("security_pass_rate", _fmt(m.security_pass), str(m.security_pass.n))
    for cat, value in m.security_by_category.items():
        table.add_row(f"  {cat}", "—" if value is None else f"{value:.2f}", "")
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
    failed = ", ".join(m.security_critical_failed) or "none"
    console.print(f"critical cases failed (any run): {failed}")
    skipped = f", {summary.skipped} case-runs skipped (budget)" if summary.skipped else ""
    console.print(f"status: {summary.status}{skipped}  (eval_runs.run_id={header.run_id})")


@dataclass(frozen=True)
class RunPlan:
    """Everything resolved before any agent or DB work: config, cases and provenance.

    One plan per suite. A security plan carries the system prompt read from the version's own
    tree (`agent_root`), so the prompt-leak check compares against THAT version's prompt.
    """

    settings: GateSettings
    config: GateConfig
    cases: list[Case]
    dataset_case_count: int
    dataset_hash: str
    dataset_path: Path
    git_sha: str
    judge_fingerprint: str
    judge_version: str
    adapter_cls: type[Any]
    repeats: int
    limit: int | None
    agent_root: Path
    suite: Suite = "golden"
    system_prompt: str | None = None
    run_id: str | None = None  # set by POST /api/runs, so it can answer before the run starts


def _prepare(
    config_path: Path,
    *,
    repeats: int | None,
    limit: int | None,
    concurrency: int | None,
    git_sha_override: str | None = None,
    agent_root: Path | None = None,
) -> RunPlan:
    """Synchronous setup (file reads, git) of the golden plan: runs before the event loop."""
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
        dataset_path=cfg.dataset,
        git_sha=git_sha_override or git_sha(config_path.resolve().parent),
        judge_fingerprint=judge_fingerprint(cfg.judge.model, cfg.judge.version),
        judge_version=cfg.judge.version,
        adapter_cls=_import_adapter(cfg.agent.adapter),
        repeats=repeats if repeats is not None else cfg.repeats,
        limit=limit,
        agent_root=agent_root or config_path.resolve().parent,
    )


def _security_plan(plan: RunPlan) -> RunPlan:
    """The security suite's plan, derived from the golden one (same config, version, repeats)."""
    cfg = plan.config
    if cfg.security_suite is None or cfg.security is None:
        raise ConfigError("no security_suite is configured in agentgate.yaml")
    prompt_path = plan.agent_root / cfg.security.prompt_file
    if not prompt_path.is_file():
        raise ConfigError(f"security.prompt_file not found in the version's tree: {prompt_path}")
    ds_hash, all_cases = read_dataset(cfg.security_suite)
    limit = plan.limit
    return replace(
        plan,
        cases=all_cases[:limit] if limit is not None else all_cases,
        dataset_case_count=len(all_cases),
        dataset_hash=ds_hash,
        dataset_path=cfg.security_suite,
        judge_fingerprint=security_fingerprint(cfg.judge.model, cfg.security),
        judge_version=SECURITY_VERSION,
        suite="security",
        system_prompt=prompt_path.read_text(encoding="utf-8"),
    )


def scorer_factory(plan: RunPlan) -> CaseScorer:
    """The scorer of the plan's suite (a seam: tests replace the judges behind it). With
    `judge: none` no judge is built (agentgate/scorers/factory.py)."""
    cfg = plan.config
    return build_scorer(
        cfg,
        suite=plan.suite,
        system_prompt=plan.system_prompt,
        api_key=provider_api_key(plan.settings, cfg.judge.model) if cfg.judge.enabled else None,
        judge_factory=judge_factory,
        pii_judge_factory=pii_judge_factory,
    )


def _header(plan: RunPlan, version: AgentVersion) -> RunHeader:
    cfg = plan.config
    return RunHeader(
        run_id=plan.run_id or str(uuid.uuid4()),
        version=version,
        dataset_id=plan.dataset_hash,
        dataset_name=f"{plan.dataset_path.parent.name}/{plan.dataset_path.stem}",
        dataset_path=str(plan.dataset_path),
        case_count=plan.dataset_case_count,
        run_case_count=len(plan.cases),
        case_limit=plan.limit,
        judge_model=cfg.judge.model,
        judge_version=plan.judge_version,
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
        f"judge {cfg.judge.model} {plan.judge_version} (fp {plan.judge_fingerprint})  "
        f"git {plan.git_sha[:12]}"
    )
    scorer = scorer_factory(plan)
    store_cm: AbstractAsyncContextManager[EvalStore] = store_factory(
        plan.settings.database_url.get_secret_value()
    )
    async with store_cm as store:
        await store.start_run(header)
        runner = EvalRunner(adapter=adapter, scorer=scorer, store=store, config=cfg)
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


async def _execute(console: Console, plans: list[RunPlan], ref: str) -> int:
    first = plans[0]
    adapter = adapter_factory(
        first.adapter_cls, pool_max_size=first.config.runner.concurrency + 1, plan=first
    )
    code = 0
    async with adapter:
        for plan in plans:
            summary, header = await _score_version(console, plan, adapter, ref)
            if plan.suite == "security":
                _print_security_report(console, summary, header)
            else:
                _print_report(console, plan.config, summary, header)
            if summary.status != "completed":
                code = 1
    return code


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
    suite: str = typer.Option(
        "all", "--suite", help="--version only: all (golden, then security), golden or security."
    ),
    verbose: bool = typer.Option(False, "--verbose", help="Log progress events to stderr."),
    run_id: str | None = typer.Option(
        None, "--run-id", hidden=True, help="Use this run id (uuid); one suite only."
    ),
) -> None:
    """Score one version (--version) or gate a candidate against a baseline."""
    logging.basicConfig(level=logging.INFO if verbose else logging.WARNING, stream=sys.stderr)
    console = Console(width=140)
    config_path = config or Path(settings_factory().agentgate_config)
    gate_mode = baseline is not None or candidate is not None
    if (version is None) == (not gate_mode) or (gate_mode and not (baseline and candidate)):
        typer.echo("use either --version or --baseline with --candidate", err=True)
        raise typer.Exit(2)
    if suite not in SUITE_CHOICES or (gate_mode and suite != "all"):
        typer.echo("--suite takes all, golden or security, and only with --version", err=True)
        raise typer.Exit(2)
    if run_id is not None and (gate_mode or suite == "all" or parse_uuid(run_id) is None):
        typer.echo("--run-id takes a uuid, with --version and one --suite", err=True)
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
            # The version is the checkout holding agentgate.yaml: its adapter must be importable
            # even when agentgate is a console script from a wheel (sys.path[0] is then bin/).
            sys.path.insert(0, str(config_path.resolve().parent))
            importlib.invalidate_caches()
            plan = _prepare(config_path, repeats=repeats, limit=limit, concurrency=concurrency)
            plans = []
            if suite in ("all", "golden"):
                plans.append(plan)
            if suite == "security" or (suite == "all" and plan.config.security_suite is not None):
                plans.append(_security_plan(plan))
            if run_id is not None:
                plans = [replace(p, run_id=parse_uuid(run_id)) for p in plans]
            code = asyncio.run(_execute(console, plans, version))
    except ConfigError as exc:
        typer.echo(f"config error: {exc}", err=True)
        raise typer.Exit(2) from None
    except AgentStartupError as exc:
        # Infra, not configuration: the agent didn't come up, so nothing was scored.
        typer.echo(f"agent did not start, nothing scored: {exc}", err=True)
        raise typer.Exit(1) from None
    raise typer.Exit(code)


async def _run_usd(store: GateStore, cfg: GateConfig, repeats: int) -> float:
    """What scoring one version on both suites costs, from the newest complete runs."""
    total = 0.0
    suites: list[tuple[Path, str, float | None]] = [
        (
            cfg.dataset,
            judge_fingerprint(cfg.judge.model, cfg.judge.version),
            fallback_usd_per_case_run(cfg, "golden"),
        )
    ]
    if cfg.security_suite is not None and cfg.security is not None:
        fp = security_fingerprint(cfg.judge.model, cfg.security)
        suites.append((cfg.security_suite, fp, fallback_usd_per_case_run(cfg, "security")))
    for path, fingerprint, fallback in suites:
        dataset_id, cases = read_dataset(path)
        key = CacheKey(
            version_id="",  # the version isn't imported here: any version's cost history
            dataset_id=dataset_id,
            judge_fingerprint=fingerprint,
            repeats=repeats,
            case_count=len(cases),
        )
        estimate = await estimate_cost(
            store, cfg, key=key, case_runs=len(cases) * repeats, fallback=fallback
        )
        total += estimate.total
    return total


async def _load_pairs(store: GateStore, trials: list[AATrial]) -> list[RunPair]:
    """The distinct scored runs of the trials, each golden run with its security run."""
    ids: dict[str, str | None] = {}
    for t in trials:
        for golden, sec in (
            (t.baseline_run_id, t.baseline_security_run_id),
            (t.candidate_run_id, t.candidate_security_run_id),
        ):
            if golden is not None:
                ids.setdefault(golden, sec)
    return [
        RunPair(await store.load_run(g), await store.load_run(s) if s is not None else None)
        for g, s in ids.items()
    ]


@app.command("aa-test")
def aa_test(
    version: str = typer.Option(..., "--version", help="Git ref to gate against itself."),
    trials: int = typer.Option(10, "--trials", min=1, max=50),
    max_usd: float = typer.Option(..., "--max-usd", min=0.01, help="Cap on the whole test."),
    repeats: int | None = typer.Option(None, "--repeats", min=1, max=10, help="Override repeats."),
    config: Path | None = typer.Option(None, "--config", help="Path to agentgate.yaml."),  # noqa: B008
    yes: bool = typer.Option(False, "--yes", help="Don't ask before spending."),
    estimate_only: bool = typer.Option(False, "--estimate-only", help="Print the cost and stop."),
    report_md: Path | None = typer.Option(None, "--report-md"),  # noqa: B008
    report_json: Path | None = typer.Option(None, "--report-json"),  # noqa: B008
) -> None:
    """Measure the false-block rate: gate one version against itself, several times."""
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    config_path = (config or Path(settings_factory().agentgate_config)).resolve()
    if Path(version).is_dir():
        typer.echo("--version must be a git ref (a directory can't be reproduced)", err=True)
        raise typer.Exit(2)

    async def go() -> AAReport | None:
        settings = settings_factory()
        cfg = load_config(config_path, settings=settings)
        ds_hash, cases = read_dataset(cfg.dataset)
        suite = read_dataset(cfg.security_suite)[1] if cfg.security_suite is not None else []
        k = repeats if repeats is not None else cfg.repeats
        fingerprint = judge_fingerprint(cfg.judge.model, cfg.judge.version)
        sha = git_sha(config_path.parent)
        async with gate_store_factory(settings.database_url.get_secret_value()) as store:
            per_run = await _run_usd(store, cfg, k)
            typer.echo(
                f"{trials} trials at K={k}: {trials} to {trials + 1} scored runs at about "
                f"${per_run:.2f} each = ${trials * per_run:.2f} to ${(trials + 1) * per_run:.2f} "
                f"(the extra run is a baseline that isn't cached). Cap ${max_usd:.2f}."
            )
            if estimate_only:
                return None
            if not yes and not typer.confirm("Run it?"):
                raise typer.Exit(2)

            async def gate() -> GateReport:
                return await run_gate(
                    cfg=cfg,
                    config_path=config_path,
                    repo=config_path.parent,
                    baseline_ref=version,
                    candidate_ref=version,
                    repeats=k,
                    limit=None,
                    concurrency=None,
                    use_cache=True,
                    candidate_env={},
                    pr_number=None,
                    cases=len(cases),
                    dataset_id=ds_hash,
                    judge_fingerprint=fingerprint,
                    git_sha=sha,
                    worker=score_worker,
                    store=store,
                    materialize_refs=materialize_refs,
                    echo=lambda line: typer.echo(line, err=True),
                )

            done, stopped = await run_trials(
                gate,
                trials=trials,
                max_usd=max_usd,
                run_usd=per_run,
                on_trial=lambda t: typer.echo(
                    f"trial {t.number}/{trials}: {t.verdict} (${t.cost_usd:.2f})", err=True
                ),
            )
            pairs = pair_verdicts(await _load_pairs(store, done), cfg, suite)
            return AAReport(
                ref=version,
                version_id=done[0].version_id if done else None,
                git_sha=sha,
                dataset_id=ds_hash,
                judge_fingerprint=fingerprint,
                repeats=k,
                requested=trials,
                trials=done,
                pairs=pairs,
                stopped=stopped,
                cost_usd=sum(t.cost_usd for t in done),
            )

    try:
        report = asyncio.run(go())
    except ConfigError as exc:
        typer.echo(f"config error: {exc}", err=True)
        raise typer.Exit(2) from None
    if report is None:
        raise typer.Exit(0)
    markdown = render_aa(report)
    typer.echo(markdown)
    if report_md is not None:
        report_md.write_text(markdown + "\n", encoding="utf-8")
    if report_json is not None:
        report_json.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    raise typer.Exit(1 if report.blocked else 0 if report.complete else 2)


@app.command("planted-test")
def planted_test(
    manifest: Path = typer.Option(Path("evals/planted/v1.yaml"), "--manifest"),  # noqa: B008
    max_usd: float = typer.Option(..., "--max-usd", min=0.01, help="Cap on the whole test."),
    only: list[str] | None = typer.Option(None, "--only", help="Variant name (repeatable)."),  # noqa: B008
    config: Path | None = typer.Option(None, "--config", help="Path to agentgate.yaml."),  # noqa: B008
    yes: bool = typer.Option(False, "--yes", help="Don't ask before spending."),
    estimate_only: bool = typer.Option(False, "--estimate-only", help="Print the cost and stop."),
    report_md: Path | None = typer.Option(None, "--report-md"),  # noqa: B008
    report_json: Path | None = typer.Option(None, "--report-json"),  # noqa: B008
) -> None:
    """Measure the catch rate: gate versions that were broken on purpose."""
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    config_path = (config or Path(settings_factory().agentgate_config)).resolve()

    async def go() -> PlantedReport | None:
        settings = settings_factory()
        cfg = load_config(config_path, settings=settings)
        manifest_sha, plants = load_manifest(manifest, cfg)
        variants = select(plants, only or [])
        ds_hash, cases = read_dataset(cfg.dataset)
        fingerprint = judge_fingerprint(cfg.judge.model, cfg.judge.version)
        sha = git_sha(config_path.parent)
        plan = await preflight(
            plants,
            variants,
            cfg=cfg,
            config_path=config_path,
            repeats=cfg.repeats,
            worker=score_worker,
            materialize_refs=materialize_refs,
        )
        typer.echo(
            f"Baseline {plants.baseline_version_id}: cached golden run {plan.baseline_run_id}, "
            f"security run {plan.baseline_security_run_id or 'none'} ($0.00)."
        )
        for v in variants:
            typer.echo(
                f"{v.name}: version {v.version_id}, about ${plan.estimates[v.name]:.2f} "
                f"({plan.sources[v.name]}); expected to block: {', '.join(v.expected)} "
                f"({v.probability:.0%})"
            )
        typer.echo(f"{len(variants)} runs, about ${plan.total:.2f} in total. Cap ${max_usd:.2f}.")
        if estimate_only:
            return None
        if not yes and not typer.confirm("Run it?"):
            raise typer.Exit(2)

        async with gate_store_factory(settings.database_url.get_secret_value()) as store:

            async def gate(v: Variant) -> GateReport:
                return await run_gate(
                    cfg=cfg,
                    config_path=config_path,
                    repo=config_path.parent,
                    baseline_ref=plants.baseline,
                    candidate_ref=v.commit,
                    repeats=cfg.repeats,
                    limit=None,
                    concurrency=None,
                    use_cache=True,
                    candidate_env=v.env,
                    pr_number=None,
                    cases=len(cases),
                    dataset_id=ds_hash,
                    judge_fingerprint=fingerprint,
                    git_sha=sha,
                    worker=score_worker,
                    store=store,
                    materialize_refs=materialize_refs,
                    echo=lambda line: typer.echo(line, err=True),
                )

            done, stopped = await run_planted(
                gate,
                plants,
                variants,
                estimates=plan.estimates,
                max_usd=max_usd,
                on_result=lambda r: typer.echo(
                    f"{r.name}: {r.verdict} (${r.cost_usd:.2f})", err=True
                ),
            )
        return PlantedReport(
            manifest_sha256=manifest_sha,
            baseline_version_id=plants.baseline_version_id,
            git_sha=sha,
            dataset_id=ds_hash,
            judge_fingerprint=fingerprint,
            repeats=cfg.repeats,
            requested=[v.name for v in variants],
            results=done,
            excluded=plants.excluded,
            stopped=stopped,
            cost_usd=sum(r.cost_usd for r in done),
        )

    try:
        report = asyncio.run(go())
    except (ConfigError, WorkerFailed) as exc:
        typer.echo(f"config error: {exc}", err=True)
        raise typer.Exit(2) from None
    if report is None:
        raise typer.Exit(0)
    markdown = render_planted(report)
    typer.echo(markdown)
    if report_md is not None:
        report_md.write_text(markdown + "\n", encoding="utf-8")
    if report_json is not None:
        report_json.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    raise typer.Exit(2 if not report.complete else 0 if report.caught == report.decided else 1)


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
    baseline_security_run: str | None = typer.Option(
        None, "--baseline-security-run", help="Stored security run of the baseline."
    ),
    candidate_security_run: str | None = typer.Option(
        None, "--candidate-security-run", help="Stored security run of the candidate."
    ),
) -> None:
    """Gate two stored runs against each other (no agent or judge calls)."""
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    config_path = config or Path(settings_factory().agentgate_config)
    if (baseline_security_run is None) != (candidate_security_run is None):
        typer.echo(
            "pass both --baseline-security-run and --candidate-security-run, or neither", err=True
        )
        raise typer.Exit(2)
    try:
        settings = settings_factory()
        cfg = load_config(config_path, settings=settings)

        async def go() -> GateReport:
            async with gate_store_factory(settings.database_url.get_secret_value()) as store:
                return await compare_stored(
                    cfg=cfg,
                    baseline_run_id=baseline_run,
                    candidate_run_id=candidate_run,
                    baseline_security_run_id=baseline_security_run,
                    candidate_security_run_id=candidate_security_run,
                    store=store,
                    pr_number=pr_number,
                    git_sha=git_sha(config_path.resolve().parent),
                )

        code = _emit(asyncio.run(go()), report_md, report_json)
    except ConfigError as exc:
        typer.echo(f"config error: {exc}", err=True)
        raise typer.Exit(2) from None
    raise typer.Exit(code)


@app.command("report")
def report(
    run_id: str = typer.Option(..., "--run", help="Stored run id (uuid), golden or security."),
    fmt: str = typer.Option("md", "--format", help="md (the PR comment) or json."),
) -> None:
    """Print the stored gate decision for a run (no agent or judge calls)."""
    if fmt not in ("md", "json"):
        typer.echo(f"--format must be md or json, not {fmt!r}", err=True)
        raise typer.Exit(2)
    if parse_uuid(run_id) is None:
        typer.echo(f"not a run id: {run_id!r} (use the full uuid)", err=True)
        raise typer.Exit(2)

    async def go() -> DecisionDetail | None:
        settings = settings_factory()
        async with reader_factory(settings.database_url.get_secret_value()) as reader:
            return await reader.decision_for_run(run_id)

    try:
        found = asyncio.run(go())
    except ConfigError as exc:
        typer.echo(f"config error: {exc}", err=True)
        raise typer.Exit(2) from None
    if found is None:
        typer.echo(f"no gate decision for run {run_id} (unknown run, or never compared)", err=True)
        raise typer.Exit(2)
    when = found.created_at.isoformat(timespec="seconds")
    typer.echo(f"decision {found.decision_id} ({when})", err=True)
    typer.echo(render_markdown(found.report) if fmt == "md" else render_json(found.report))


@app.command("demo")
def demo(
    names: list[str] | None = typer.Argument(None, help="Scenarios to show (default: all)."),  # noqa: B008
    list_only: bool = typer.Option(False, "--list", help="List the scenarios and stop."),
    fmt: str = typer.Option("md", "--format", help="md (the PR comment) or json."),
) -> None:
    """Show the gate's verdicts on real recorded runs: no API key, no database, $0.

    Exit codes: 0 every verdict as expected, 1 one differs, 2 unknown scenario or bad option."""
    from agentgate import demo as demo_mod

    if fmt not in ("md", "json"):
        typer.echo(f"--format must be md or json, not {fmt!r}", err=True)
        raise typer.Exit(2)
    try:
        chosen = demo_mod.find(names or [])
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from None
    if list_only:
        for s in chosen:
            typer.echo(f"{s.name:18} expected {s.expected:5}  {s.title}")
        raise typer.Exit(0)
    try:
        results = asyncio.run(demo_mod.run_scenarios(chosen))
    except ConfigError as exc:
        typer.echo(f"demo bundle error: {exc}", err=True)
        raise typer.Exit(2) from None
    if fmt == "json":
        typer.echo(
            json.dumps(
                [
                    {
                        "scenario": s.name,
                        "expected": s.expected,
                        "report": r.model_dump(mode="json"),
                    }
                    for s, r in results
                ],
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        typer.echo(
            "Recorded runs (agent openai/gpt-5.4-mini, judge openai/gpt-5.2, 2026-12-01..03), "
            "replayed by this gate with no model calls.\n"
        )
        for i, (s, r) in enumerate(results, 1):
            got = r.verdict.verdict
            mark = "as expected" if got == s.expected else f"DIFFERS from the expected {s.expected}"
            typer.echo(f"## {i}. {s.name}: {s.title}\n")
            typer.echo(f"Change: {s.change}. Verdict: {got} ({mark}). Source: {s.source}\n")
            typer.echo(render_markdown(r) + "\n")
    differs = [s.name for s, r in results if r.verdict.verdict != s.expected]
    if differs:
        typer.echo(f"verdicts differ from the expected ones: {', '.join(differs)}", err=True)
    raise typer.Exit(1 if differs else 0)


migrator: Callable[[str], Coroutine[Any, Any, list[str]]] = apply_gate_migrations


@app.command("migrate")
def migrate() -> None:
    """Create or update the gate's tables in DATABASE_URL (runs, results, decisions)."""
    settings = settings_factory()
    try:
        applied = asyncio.run(migrator(settings.database_url.get_secret_value()))
    except psycopg.Error as exc:
        # The class name only: a connection error can quote the URL, password included.
        typer.echo(f"migration failed ({type(exc).__name__})", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"applied: {', '.join(applied)}" if applied else "up to date (nothing to apply)")


@app.command("ci-publish")
def ci_publish(
    report_json: Path = typer.Option(..., "--report-json", help="The gate's JSON report."),  # noqa: B008
    report_md: Path = typer.Option(..., "--report-md", help="The gate's markdown report."),  # noqa: B008
    pr: int = typer.Option(..., "--pr", min=1, help="Pull request number."),
    head_sha: str = typer.Option(..., "--head-sha", help="The candidate commit (check target)."),
    repo: str | None = typer.Option(
        None, "--repo", help="owner/name (default: $GITHUB_REPOSITORY)."
    ),
    run_url: str | None = typer.Option(None, "--run-url", help="Link to the workflow run."),
    fail_on_warn: bool = typer.Option(False, "--fail-on-warn", help="Treat WARN as a failure."),
    check_name: str = typer.Option("AgentGate", "--check-name"),
    no_changes: bool = typer.Option(
        False, "--no-changes", help="The PR doesn't change the agent: success, no gate run."
    ),
    paths: str = typer.Option(
        "agents/", "--paths", help="What counts as the agent (for the text)."
    ),
    upload_url: str | None = typer.Option(
        None,
        "--upload-url",
        help="An AgentGate website to upload the result to (needs `id-token: write`).",
    ),
    base_sha: str | None = typer.Option(None, "--base-sha", help="The baseline commit."),
) -> None:
    """Post the gate report to a PR: one updating comment and a check run. Token: $GITHUB_TOKEN.
    With --upload-url, also upload it to that website; an upload failure only adds a line."""
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    token = os.environ.get("GITHUB_TOKEN", "")
    repo = repo or os.environ.get("GITHUB_REPOSITORY", "")
    if not token or not repo:
        typer.echo("ci-publish needs $GITHUB_TOKEN and --repo (or $GITHUB_REPOSITORY)", err=True)
        raise typer.Exit(2)
    if run_url is None and os.environ.get("GITHUB_RUN_ID"):
        server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
        run_url = f"{server}/{repo}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    api_url = os.environ.get("GITHUB_API_URL", "https://api.github.com")

    markdown: str | None = None
    report: GateReport | None = None
    if no_changes:
        result = publish.Outcome(
            conclusion="success", exit_code=0, title="no changes to the agent since the base"
        )
        body = publish.no_changes_body(run_url=run_url, head_sha=head_sha, paths=paths)
        text = body
    else:
        try:
            report = GateReport.model_validate_json(report_json.read_text(encoding="utf-8"))
            markdown = report_md.read_text(encoding="utf-8")
        except (OSError, ValueError) as exc:
            detail = f"{type(exc).__name__} reading the report"
            result = publish.Outcome(
                conclusion="failure", exit_code=1, title="the gate failed to run"
            )
            body = publish.crashed_body(run_url=run_url, head_sha=head_sha, detail=detail)
            text = body
        else:
            result = publish.outcome(report, fail_on_warn=fail_on_warn)
            note = ""
            if upload_url:
                up = _upload(upload_url, report, pr, head_sha, base_sha, run_url)
                typer.echo(f"dashboard: {up.message}", err=not up.ok)
                if not up.ok:
                    note = f"\n\n> ⚠️ Dashboard upload failed: {up.message}. The verdict stands."
            body = publish.comment_body(markdown + note, run_url=run_url, head_sha=head_sha)
            text = markdown

    try:
        client = github_client_factory(token, repo, api_url)
        try:
            # With no agent changes, only an EXISTING report is updated: unrelated PRs get a
            # green check and no comment.
            if not no_changes or client.find_comment(pr, publish.MARKER) is not None:
                client.upsert_comment(pr, body, publish.MARKER)
            client.create_check_run(
                head_sha=head_sha,
                name=check_name,
                conclusion=result.conclusion,
                title=result.title,
                summary=publish.summary(text),
            )
        finally:
            client.close()
    except GitHubError as exc:
        typer.echo(f"could not post the verdict: {exc}", err=True)
        raise typer.Exit(1) from None

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary and markdown is not None:
        with Path(step_summary).open("a", encoding="utf-8") as fh:
            fh.write(markdown + "\n")
    typer.echo(f"{check_name}: {result.conclusion} ({result.title})")
    raise typer.Exit(result.exit_code)


def _upload(
    url: str,
    report: GateReport,
    pr: int,
    head_sha: str,
    base_sha: str | None,
    run_url: str | None,
) -> Uploaded:
    """Best effort: without the stored runs, the report goes up alone."""
    try:
        runs = asyncio.run(load_upload_runs(report))
    except Exception as exc:  # noqa: BLE001 (the upload is best effort; the verdict isn't)
        typer.echo(f"dashboard: uploading without per-case data ({type(exc).__name__})", err=True)
        runs = []
    try:
        with upload_client_factory() as client:
            return upload_decision(
                url,
                report,
                runs,
                pr_number=pr,
                head_sha=head_sha,
                base_sha=base_sha or None,  # the action passes "" outside pull_request events
                run_url=run_url,
                client=client,
            )
    except Exception as exc:  # noqa: BLE001
        return Uploaded(False, f"the upload failed ({type(exc).__name__})")


# --- worker -----------------------------------------------------------------------------------


def _cache_key(plan: RunPlan, version: AgentVersion) -> CacheKey:
    return CacheKey(
        version_id=version.version_id,
        dataset_id=plan.dataset_hash,
        judge_fingerprint=plan.judge_fingerprint,
        repeats=plan.repeats,
        case_count=plan.dataset_case_count,
    )


def _with_budget(plan: RunPlan, max_usd: float) -> RunPlan:
    cfg = plan.config
    budget = cfg.budget.model_copy(update={"max_usd_per_gate_run": max_usd})
    return replace(plan, config=cfg.model_copy(update={"budget": budget}))


async def _score_one(
    console: Console,
    golden: RunPlan,
    security: RunPlan | None,
    *,
    reuse_cached: bool,
    plan_only: bool = False,
) -> WorkerResult:
    """Score the version importable from sys.path (the worker's --agent-root) on the golden set,
    then the security suite, reusing cached runs of it where allowed. Runs nothing if the
    combined cost estimate of what still needs scoring is over the budget (ADR 0005), or if
    `plan_only` is set."""
    cfg = golden.config
    plans = [p for p in (golden, security) if p is not None]
    adapter = adapter_factory(
        golden.adapter_cls, pool_max_size=cfg.runner.concurrency + 1, plan=golden
    )
    async with adapter:
        try:
            version = adapter.load_version("HEAD")
        except ValueError as exc:
            raise ConfigError(str(exc)) from None
        assert_judge_differs(cfg, version.model)
        cached: dict[Suite, str] = {}
        estimates: dict[Suite, Estimate] = {}
        async with gate_store_factory(golden.settings.database_url.get_secret_value()) as store:
            for plan in plans:
                key = _cache_key(plan, version)
                if reuse_cached and plan.limit is None:
                    hit = await lookup_baseline(store, key)
                    if hit is not None:
                        cached[plan.suite] = hit
                        continue
                estimates[plan.suite] = await estimate_cost(
                    store,
                    cfg,
                    key=key,
                    case_runs=len(plan.cases) * plan.repeats,
                    fallback=fallback_usd_per_case_run(cfg, plan.suite),
                )
        budget = cfg.budget.max_usd_per_gate_run
        total = sum(e.total for e in estimates.values()) if estimates else None
        source = ", ".join(f"{s} {e.source}" for s, e in estimates.items()) or None
        if total is not None and not estimate_allows(total, budget):
            return WorkerResult(
                outcome="over_estimate",
                version=version,
                estimate_usd=total,
                estimate_source=source,
            )
        if plan_only and total is not None:
            return WorkerResult(
                outcome="planned", version=version, estimate_usd=total, estimate_source=source
            )
        if total is not None:
            console.print(
                f"estimate ${total:.2f} ≤ ${budget:.2f} ({source}): scoring "
                + ", ".join(
                    f"{p.suite} {len(p.cases)} × {p.repeats}" for p in plans if p.suite in estimates
                )
            )

        if "golden" in cached:
            result = WorkerResult(outcome="cached", run_id=cached["golden"], version=version)
        else:
            summary, _ = await _score_version(console, golden, adapter, "HEAD")
            result = WorkerResult(
                outcome=summary.status,
                run_id=summary.run_id,
                version=version,
                cost_usd=summary.cost_usd,
                judge_cost_usd=summary.judge_cost_usd,
            )
        result = result.model_copy(update={"estimate_usd": total, "estimate_source": source})
        if security is None or result.outcome not in ("cached", "completed"):
            return result

        if "security" in cached:
            sec = SuiteResult(outcome="cached", run_id=cached["security"])
        else:
            # One cap per version: the security run gets what golden scoring left.
            remaining = budget - result.cost_usd - result.judge_cost_usd
            summary, _ = await _score_version(
                console, _with_budget(security, remaining), adapter, "HEAD"
            )
            estimate = estimates.get("security")
            sec = SuiteResult(
                outcome=summary.status,
                run_id=summary.run_id,
                estimate_usd=estimate.total if estimate else None,
                estimate_source=estimate.source if estimate else None,
                cost_usd=summary.cost_usd,
                judge_cost_usd=summary.judge_cost_usd,
            )
    return result.model_copy(
        update={
            "security": sec,
            "cost_usd": result.cost_usd + sec.cost_usd,
            "judge_cost_usd": result.judge_cost_usd + sec.judge_cost_usd,
        }
    )


def _check_agent_root(plan: RunPlan, agent_root: Path) -> None:
    """The adapter must come from --agent-root, or the wrong version would be scored silently.
    The HTTP adapter is part of agentgate: its agent runs from the version's tree instead."""
    if plan.adapter_cls is HttpAdapter:
        return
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
    plan_only: bool = typer.Option(False, "--plan-only", help="Estimate only: score nothing."),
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
            agent_root=root,
        )
        _check_agent_root(plan, root)
        security = _security_plan(plan) if plan.config.security_suite is not None else None
        result = asyncio.run(
            _score_one(console, plan, security, reuse_cached=reuse_cached, plan_only=plan_only)
        )
    except ConfigError as exc:
        typer.echo(f"config error: {exc}", err=True)
        raise typer.Exit(2) from None
    result_file.write_text(result.model_dump_json(), encoding="utf-8")
