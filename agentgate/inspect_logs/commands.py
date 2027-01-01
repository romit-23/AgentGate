"""The `inspect-compare` command; `register(app)` adds it to the agentgate CLI.

`agentgate inspect-compare BASELINE CANDIDATE`: compare two Inspect AI logs of the same task,
sample by sample. The report goes to stdout, errors to stderr. No model is called and nothing is
written.

Exit codes: 0 pass (warnings included), 1 block, 2 no verdict, not comparable, a configuration
error or an unexpected one. A crash must not exit 1: CI would read it as a block.
"""

from __future__ import annotations

import traceback
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn

import typer

from agentgate.doctor.commands import safe
from agentgate.inspect_logs.model import (
    InspectComparison,
    InspectLogError,
    InspectRun,
    InspectVerdict,
    NotComparableError,
)
from agentgate.inspect_logs.report import render_json, render_markdown

EXIT_CODES: dict[InspectVerdict, int] = {"pass": 0, "warn": 0, "block": 1, "no_verdict": 2}


def _read_run(path: Path, *, scorer: str | None, key: str | None) -> InspectRun:
    from agentgate.inspect_logs.reader import read_run

    return read_run(path, scorer=scorer, key=key)


def _compare_logs(
    base: InspectRun,
    cand: InspectRun,
    *,
    max_drop: float,
    max_missing_rate: float,
    min_samples: int,
    allow_partial: bool,
) -> InspectComparison:
    from agentgate.inspect_logs.compare import compare_logs

    return compare_logs(
        base,
        cand,
        max_drop=max_drop,
        max_missing_rate=max_missing_rate,
        min_samples=min_samples,
        allow_partial=allow_partial,
    )


# Seams (tests replace them). The real ones import on use, so the CLI starts without inspect_ai.
run_reader: Callable[..., InspectRun] = _read_run
log_comparer: Callable[..., InspectComparison] = _compare_logs


def _partial_would_help(base: InspectRun, cand: InspectRun) -> bool:
    """The sample sets differ but overlap, so --allow-partial has something to pair."""
    a, b = ({s.sample_id for s in run.samples} for run in (base, cand))
    return a != b and bool(a & b)


def _unexpected(exc: Exception) -> NoReturn:
    typer.echo("internal error (please report it):", err=True)
    typer.echo("".join(traceback.format_exception(exc)), err=True)
    raise typer.Exit(2) from None


def inspect_compare(
    baseline: Path = typer.Argument(..., help="Inspect log of the baseline (.eval or .json)."),  # noqa: B008
    candidate: Path = typer.Argument(..., help="Inspect log of the candidate."),  # noqa: B008
    scorer: str | None = typer.Option(
        None, "--scorer", help="Score to compare, when a log has more than one."
    ),
    key: str | None = typer.Option(
        None, "--key", help="Key to compare, when the score's value is a dict."
    ),
    max_drop: float = typer.Option(
        0.05, "--max-drop", help="Allowed drop of the mean score, on the 0-1 scale."
    ),
    max_missing_rate: float = typer.Option(
        0.05,
        "--max-missing-rate",
        help="Share of errored or unscored samples above which there is no verdict.",
    ),
    min_samples: int = typer.Option(
        10, "--min-samples", help="Fewest paired samples for a verdict."
    ),
    allow_partial: bool = typer.Option(
        False, "--allow-partial", help="Compare the shared samples when the sample sets differ."
    ),
    fmt: str = typer.Option("md", "--format", help="md or json."),
) -> None:
    """Compare two Inspect AI logs of the same task: paired difference, 95% CI and verdict."""
    if fmt not in ("md", "json"):
        typer.echo(f"--format must be md or json, not {fmt!r}", err=True)
        raise typer.Exit(2)
    try:
        base = run_reader(baseline, scorer=scorer, key=key)
        cand = run_reader(candidate, scorer=scorer, key=key)
    except InspectLogError as exc:
        typer.echo(f"error: {safe(str(exc))}", err=True)
        raise typer.Exit(2) from None
    except Exception as exc:
        _unexpected(exc)
    try:
        result = log_comparer(
            base,
            cand,
            max_drop=max_drop,
            max_missing_rate=max_missing_rate,
            min_samples=min_samples,
            allow_partial=allow_partial,
        )
    except NotComparableError as exc:
        typer.echo("error: these logs can't be compared:", err=True)
        for reason in exc.reasons:
            typer.echo(f"  {safe(reason)}", err=True)
        if not allow_partial and _partial_would_help(base, cand):
            typer.echo("Use --allow-partial to compare only the samples in both logs.", err=True)
        raise typer.Exit(2) from None
    except ValueError as exc:  # an option value out of range
        typer.echo(f"config error: {safe(str(exc))}", err=True)
        raise typer.Exit(2) from None
    except Exception as exc:
        _unexpected(exc)
    try:
        report = render_markdown(result) if fmt == "md" else render_json(result)
    except Exception as exc:
        _unexpected(exc)
    typer.echo(report)
    raise typer.Exit(EXIT_CODES[result.verdict])


def register(app: typer.Typer) -> None:
    app.command("inspect-compare")(inspect_compare)
