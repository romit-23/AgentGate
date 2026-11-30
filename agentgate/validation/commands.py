"""`agentgate judge-sample | judge-label | judge-score | judge-validate` (PRD 7.9 and 8, ADR 0008).

Everything works on stored answers. Only `judge-score` calls the judge (and costs money): it
scores a sample with other judge versions, after printing an estimate and asking.
`judge-validate` exit codes: 0 both metrics reach the target, 1 one doesn't, 2 incomplete or
configuration error.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

import typer
from pydantic import SecretStr
from rich.console import Console

from agentgate.config import ConfigError, load_config
from agentgate.provenance import git_sha, read_dataset
from agentgate.scorers.judge import DeepEvalJudge, Judge, JudgeLLM
from agentgate.scorers.rubrics import JUDGE_PROMPTS, judge_fingerprint
from agentgate.settings import GateSettings, provider_api_key
from agentgate.store import ensure_schema, open_store
from agentgate.validation.agreement import render_markdown, validate
from agentgate.validation.groundedness_sample import draw_groundedness_sample
from agentgate.validation.labeler import run_labeler, show_rules
from agentgate.validation.labels import read_labels
from agentgate.validation.rescore import Scores, apply_scores, score_groundedness, write_scores
from agentgate.validation.sample import StoredAnswer, draw_sample, read_sample, write_sample

DEFAULT_SAMPLE = Path("evals/judge_validation/sample-v1.json")
DEFAULT_LABELS = Path("evals/human_labels.jsonl")
DEFAULT_SIZE = 35
DEFAULT_SEED = 20261130
USD_PER_ANSWER = 0.0128  # a whole judged case-run (both metrics): an upper bound here
VALIDATE_EXIT = {"pass": 0, "fail": 1, "incomplete": 2}

# Seams (tests replace these).
settings_factory: Callable[[], GateSettings] = GateSettings
ask: Callable[[str], str] = input


def judges_factory(
    versions: list[str],
    *,
    model: str,
    api_key: SecretStr | None,
    concurrency: int,
    timeout_s: float,
) -> dict[str, Judge]:
    """One judge per version over ONE model wrapper, so identical prompts are paid for once."""
    llm = JudgeLLM(model, api_key, semaphore=asyncio.Semaphore(concurrency), timeout_s=timeout_s)
    return {v: DeepEvalJudge(llm, JUDGE_PROMPTS[v]) for v in versions}


async def load_answers(database_url: str, run_ids: list[str]) -> list[StoredAnswer]:
    async with open_store(database_url) as store:
        await ensure_schema(store)
        return await store.load_answers(run_ids)


def _config_error(exc: ConfigError) -> typer.Exit:
    typer.echo(f"config error: {exc}", err=True)
    return typer.Exit(2)


def judge_sample(
    run: list[str] = typer.Option(..., "--run", help="Stored golden run id (repeatable)."),  # noqa: B008
    out: Path = typer.Option(DEFAULT_SAMPLE, "--out", help="New sample file."),  # noqa: B008
    size: int = typer.Option(DEFAULT_SIZE, "--size", min=33, max=100),
    seed: int = typer.Option(DEFAULT_SEED, "--seed"),
    config: Path | None = typer.Option(None, "--config", help="Path to agentgate.yaml."),  # noqa: B008
    groundedness_only: bool = typer.Option(
        False, "--groundedness-only", help="A fresh sample for a new judge version (ADR 0009)."
    ),
    exclude: list[Path] | None = typer.Option(  # noqa: B008
        None, "--exclude", help="Earlier sample whose answers must not be reused (repeatable)."
    ),
) -> None:
    """Draw the blind answer sample from stored runs (once; it is committed with the labels)."""
    try:
        settings = settings_factory()
        config_path = config or Path(settings.agentgate_config)
        cfg = load_config(config_path, settings=settings)
        dataset_id, cases = read_dataset(cfg.dataset)
        answers = asyncio.run(load_answers(settings.database_url.get_secret_value(), run))
        sha = git_sha(config_path.resolve().parent)
        if groundedness_only:
            earlier = [i for path in exclude or [] for i in read_sample(path)[1].items]
            sample = draw_groundedness_sample(
                answers,
                cases,
                exclude={(i.run_id, i.case_id, i.repeat_idx) for i in earlier},
                exclude_texts={(i.case_id, i.answer) for i in earlier},
                size=size,
                seed=seed,
                judge_model=cfg.judge.model,
                git_sha=sha,
            )
        elif exclude:
            raise ConfigError("--exclude needs --groundedness-only")
        else:
            sample = draw_sample(
                answers, cases, size=size, seed=seed, judge_model=cfg.judge.model, git_sha=sha
            )
        if sample.dataset_id != dataset_id:
            raise ConfigError("the runs used a different dataset than agentgate.yaml's")
        sample_id = write_sample(out, sample)
    except ConfigError as exc:
        raise _config_error(exc) from None
    grounded = sum(i.labels_groundedness for i in sample.items)
    # No judge verdict counts here: whoever labels next should not know the mix.
    typer.echo(
        f"wrote {out} ({len(sample.items)} answers, {grounded} with groundedness, "
        f"sample {sample_id[:12]})"
    )


def judge_label(
    sample_path: Path = typer.Option(DEFAULT_SAMPLE, "--sample"),  # noqa: B008
    labels_path: Path = typer.Option(DEFAULT_LABELS, "--labels"),  # noqa: B008
    config: Path | None = typer.Option(None, "--config", help="Path to agentgate.yaml."),  # noqa: B008
) -> None:
    """Label the sampled answers one at a time. Saved as you go; run it again to resume."""
    console = Console(highlight=False)
    try:
        settings = settings_factory()
        cfg = load_config(config or Path(settings.agentgate_config), settings=settings)
        sample_id, sample = read_sample(sample_path)
        labels = read_labels(labels_path, sample_id, sample)
        show_rules(console, cfg.judge.version, sample.metrics)
        done = run_labeler(console, sample, sample_id, labels, labels_path, ask)
    except ConfigError as exc:
        raise _config_error(exc) from None
    typer.echo(f"{done} of {len(sample.items)} labeled in {labels_path}")
    if done == len(sample.items):
        typer.echo("All done. Next: agentgate judge-validate")


def judge_score(
    sample_path: Path = typer.Option(DEFAULT_SAMPLE, "--sample"),  # noqa: B008
    judge_version: list[str] = typer.Option(  # noqa: B008
        ..., "--judge-version", help="Judge version to score with (repeatable)."
    ),
    out_dir: Path = typer.Option(DEFAULT_SAMPLE.parent, "--out-dir"),  # noqa: B008
    max_usd: float = typer.Option(1.0, "--max-usd", min=0.01, help="Stop at this judge spend."),
    yes: bool = typer.Option(False, "--yes", help="Don't ask before spending."),
    config: Path | None = typer.Option(None, "--config", help="Path to agentgate.yaml."),  # noqa: B008
) -> None:
    """Score a sample's groundedness with other judge versions (calls the judge model)."""
    try:
        settings = settings_factory()
        config_path = config or Path(settings.agentgate_config)
        cfg = load_config(config_path, settings=settings)
        unknown = sorted(set(judge_version) - JUDGE_PROMPTS.keys())
        if unknown:
            raise ConfigError(f"unknown judge version {', '.join(unknown)}")
        sample_id, sample = read_sample(sample_path)
        dataset_id, cases = read_dataset(cfg.dataset)
        if sample.dataset_id != dataset_id:
            raise ConfigError("the sample used a different dataset than agentgate.yaml's")
        answers = asyncio.run(
            load_answers(settings.database_url.get_secret_value(), sample.run_ids)
        )
        n = sum(i.labels_groundedness for i in sample.items)
        typer.echo(
            f"{n} answers, judge {cfg.judge.model}: estimated up to ${n * USD_PER_ANSWER:.2f}, "
            f"hard stop ${max_usd:.2f} (versions that send the same prompts share the cost)."
        )
        if not yes and not typer.confirm("Run it?"):
            raise typer.Exit(2)

        async def go() -> tuple[dict[str, dict[str, float | None]], float]:
            judges = judges_factory(
                list(dict.fromkeys(judge_version)),
                model=cfg.judge.model,
                api_key=provider_api_key(settings, cfg.judge.model),
                concurrency=cfg.runner.judge_concurrency,
                timeout_s=cfg.judge.timeout_s,
            )
            scored = await score_groundedness(
                sample,
                answers,
                {c.id: c for c in cases},
                judges,
                max_usd=max_usd,
                concurrency=cfg.runner.judge_concurrency,
            )
            return scored, max(j.cost_usd for j in judges.values())

        scored, cost = asyncio.run(go())
        sha = git_sha(config_path.resolve().parent)
        for version, values in scored.items():
            path = out_dir / f"scores-{sample_path.stem}-{version}.json"
            write_scores(
                path,
                Scores(
                    sample_id=sample_id,
                    judge_model=cfg.judge.model,
                    judge_version=version,
                    judge_fingerprint=judge_fingerprint(cfg.judge.model, version),
                    git_sha=sha,
                    cost_usd=cost,
                    groundedness=values,
                ),
            )
            missing = sum(v is None for v in values.values())
            # No scores here: the labels may not be finished.
            typer.echo(f"wrote {path}" + (f" ({missing} not scored)" if missing else ""))
        typer.echo(f"judge cost ${cost:.4f}")
    except ConfigError as exc:
        raise _config_error(exc) from None


def judge_validate(
    labels_path: Path = typer.Option(DEFAULT_LABELS, "--labels"),  # noqa: B008
    sample_path: Path = typer.Option(DEFAULT_SAMPLE, "--sample"),  # noqa: B008
    scores_path: Path | None = typer.Option(  # noqa: B008
        None, "--scores", help="Another judge version's scores (judge-score)."
    ),
    report_json: Path | None = typer.Option(None, "--report-json"),  # noqa: B008
    report_md: Path | None = typer.Option(None, "--report-md"),  # noqa: B008
) -> None:
    """Compare the judge with the human labels: agreement and Cohen's kappa per metric."""
    try:
        sample_id, sample = read_sample(sample_path)
        labels = read_labels(labels_path, sample_id, sample)
        if scores_path is not None:
            sample = apply_scores(scores_path, sample_id, sample)
    except ConfigError as exc:
        raise _config_error(exc) from None
    report = validate(sample_id, sample, labels)
    markdown = render_markdown(report, sample)
    typer.echo(markdown)
    if report_md is not None:
        report_md.write_text(markdown + "\n", encoding="utf-8")
    if report_json is not None:
        report_json.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    raise typer.Exit(VALIDATE_EXIT[report.verdict])


def register(app: typer.Typer) -> None:
    app.command("judge-sample")(judge_sample)
    app.command("judge-label")(judge_label)
    app.command("judge-score")(judge_score)
    app.command("judge-validate")(judge_validate)
