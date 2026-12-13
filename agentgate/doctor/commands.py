"""The `doctor` command; `register(app)` adds it to the agentgate CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from agentgate.doctor.checks import DEFAULT_CONFIG, run_doctor
from agentgate.doctor.model import Report


def render_text(report: Report) -> str:
    lines = [f"AgentGate doctor: {report.repo} (config {report.config})", ""]
    width = max(len(c.id) for c in report.checks)
    for c in report.checks:
        lines.append(f"{c.status:<4}  {c.id:<{width}}  {c.summary}")
        if c.status == "GAP" and c.fix:
            lines.append(f"{'':<4}  {'':<{width}}  fix: {c.fix}")
    lines.append("")
    lines.append(f"{report.gaps} gap(s)" if report.gaps else "no gaps")
    return "\n".join(lines)


def doctor(
    repo: Annotated[
        Path, typer.Option("--repo", help="Repository to check (default: the current directory).")
    ] = Path("."),
    config: Annotated[
        Path, typer.Option("--config", help="Gate config, relative to --repo unless absolute.")
    ] = Path(DEFAULT_CONFIG),
    as_json: Annotated[bool, typer.Option("--json", help="Print the report as JSON.")] = False,
    offline: Annotated[
        bool, typer.Option("--offline", help="Don't ask GitHub (via gh) for the required check.")
    ] = False,
) -> None:
    """Check the repo's AgentGate setup: CODEOWNERS, workflows, dataset, judge, required check.

    Read-only. Exit 0 when there is no gap, 1 when there is one, 2 on a usage error.
    """
    if not repo.is_dir():
        typer.echo(f"error: --repo {repo} is not a directory", err=True)
        raise typer.Exit(2)
    report = run_doctor(repo, config, use_gh=not offline)
    if as_json:
        typer.echo(json.dumps(report.to_json(), indent=2))
    else:
        typer.echo(render_text(report))
    raise typer.Exit(report.exit_code)


def register(app: typer.Typer) -> None:
    app.command("doctor")(doctor)
