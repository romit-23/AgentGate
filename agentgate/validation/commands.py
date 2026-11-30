"""`agentgate judge-sample | judge-label | judge-validate` (PRD 7.9 and 8, ADR 0008).

No agent or judge calls: everything works on stored answers and costs nothing.
`judge-validate` exit codes: 0 both metrics reach the target, 1 one doesn't, 2 incomplete or
configuration error.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

import typer
from rich.console import Console

from agentgate.config import ConfigError, load_config
from agentgate.provenance import git_sha, read_dataset
from agentgate.settings import GateSettings
from agentgate.store import ensure_schema, open_store
from agentgate.validation.agreement import render_markdown, validate
from agentgate.validation.labeler import run_labeler, show_rules
from agentgate.validation.labels import read_labels
from agentgate.validation.sample import StoredAnswer, draw_sample, read_sample, write_sample

DEFAULT_SAMPLE = Path("evals/judge_validation/sample-v1.json")
DEFAULT_LABELS = Path("evals/human_labels.jsonl")
DEFAULT_SIZE = 35
DEFAULT_SEED = 20261130
VALIDATE_EXIT = {"pass": 0, "fail": 1, "incomplete": 2}

# Seams (tests replace these).
settings_factory: Callable[[], GateSettings] = GateSettings
ask: Callable[[str], str] = input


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
    size: int = typer.Option(DEFAULT_SIZE, "--size", min=30, max=100),
    seed: int = typer.Option(DEFAULT_SEED, "--seed"),
    config: Path | None = typer.Option(None, "--config", help="Path to agentgate.yaml."),  # noqa: B008
) -> None:
    """Draw the blind answer sample from stored runs (once; it is committed with the labels)."""
    try:
        settings = settings_factory()
        config_path = config or Path(settings.agentgate_config)
        cfg = load_config(config_path, settings=settings)
        dataset_id, cases = read_dataset(cfg.dataset)
        answers = asyncio.run(load_answers(settings.database_url.get_secret_value(), run))
        sample = draw_sample(
            answers,
            cases,
            size=size,
            seed=seed,
            judge_model=cfg.judge.model,
            git_sha=git_sha(config_path.resolve().parent),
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
        show_rules(console, cfg.judge.version)
        done = run_labeler(console, sample, sample_id, labels, labels_path, ask)
    except ConfigError as exc:
        raise _config_error(exc) from None
    typer.echo(f"{done} of {len(sample.items)} labeled in {labels_path}")
    if done == len(sample.items):
        typer.echo("All done. Next: agentgate judge-validate")


def judge_validate(
    labels_path: Path = typer.Option(DEFAULT_LABELS, "--labels"),  # noqa: B008
    sample_path: Path = typer.Option(DEFAULT_SAMPLE, "--sample"),  # noqa: B008
    report_json: Path | None = typer.Option(None, "--report-json"),  # noqa: B008
    report_md: Path | None = typer.Option(None, "--report-md"),  # noqa: B008
) -> None:
    """Compare the judge with the human labels: agreement and Cohen's kappa per metric."""
    try:
        sample_id, sample = read_sample(sample_path)
        labels = read_labels(labels_path, sample_id, sample)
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
    app.command("judge-validate")(judge_validate)
