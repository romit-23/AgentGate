"""`agentgate dataset validate <file>`: check a JSONL dataset before the gate runs it.

Prints one line per problem (`path:line: message`) and a summary line with the case count, the
kind and the sha256 prefix the gate records. Exit codes: 0 valid, 1 invalid, 2 usage error.
Only the generic checks run here, so any user's dataset can pass.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

import typer

from agentgate.datasets.validate import check_file

HASH_CHARS = 12  # same prefix length the gate prints

dataset_app = typer.Typer(
    add_completion=False, no_args_is_help=True, help="Check dataset files (JSONL)."
)


class KindChoice(StrEnum):
    golden = "golden"
    security = "security"
    auto = "auto"


@dataset_app.command("validate")
def validate(
    file: Path = typer.Argument(  # noqa: B008
        ..., exists=True, dir_okay=False, readable=True, help="JSONL dataset, one case per line."
    ),
    kind: KindChoice = typer.Option(  # noqa: B008
        KindChoice.auto,
        "--kind",
        help="golden, security, or auto (security when every case has a `security` block).",
    ),
) -> None:
    """Validate a dataset: JSON per line, the case schema, unique ids, non-empty inputs."""
    report = check_file(file, kind.value)
    for error in report.errors:
        typer.echo(str(error))
    sha = report.sha256[:HASH_CHARS] if report.sha256 else "-"
    summary = f"{report.cases} cases, kind {report.kind or 'unknown'}, sha256 {sha}"
    if report.ok:
        typer.echo(f"{file}: OK, {summary}")
        return
    typer.echo(f"{file}: {len(report.errors)} problem(s), {summary}")
    raise typer.Exit(1)


def register(app: typer.Typer) -> None:
    app.add_typer(dataset_app, name="dataset")
