"""The `init` command; `register(app)` adds it to the agentgate CLI.

Exit codes: 0 written and the dry run passed, 1 files exist (nothing written) or the dry run
failed, 2 usage error (nothing written).
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Annotated

import typer

from agentgate.config import ConfigError, GateConfig
from agentgate.scaffold.init import (
    CONFIG,
    FilesExistError,
    InitOptions,
    InitUsageError,
    dry_run,
    plan,
    write,
)

HASH_CHARS = 12
POSTGRES_HINT = (
    "docker run -d --name agentgate-db -e POSTGRES_USER=agentgate "
    "-e POSTGRES_PASSWORD=agentgate -e POSTGRES_DB=agentgate -p 127.0.0.1:5433:5432 postgres:16"
)


def _agent_line(cfg: GateConfig) -> str:
    http = cfg.agent.http
    if http is None:  # pragma: no cover - init always writes agent.http
        return cfg.agent.adapter
    if http.command:
        return f"started by AgentGate (not started now): {shlex.join(http.command)}  -> {http.url}"
    return f"running at {http.url} (you start it)"


def _summary(root: Path, written: list[Path], warnings: list[str]) -> list[str]:
    result = dry_run(root)
    cfg = result.config
    lines = [f"AgentGate init: wrote {len(written)} files in {root}"]
    reports = {result.golden.path: result.golden, result.security.path: result.security}
    width = max(len(path.relative_to(root).as_posix()) for path in written)
    for path in written:
        rel = path.relative_to(root).as_posix()
        report = reports.get(path.resolve())
        if report is None:
            lines.append(f"  {rel}")
            continue
        sha = (report.sha256 or "-")[:HASH_CHARS]
        lines.append(f"  {rel:<{width}}  {report.cases} {report.kind} cases, sha256 {sha}")
    problems = [str(e) for r in (result.golden, result.security) for e in r.errors]
    if problems:
        raise ConfigError("; ".join(problems))
    budget = cfg.budget.max_usd_per_gate_run
    lines += [
        "",
        "Dry run (no agent started, no network, no database):",
        f"  agent     {_agent_line(cfg)}",
        f"  golden    {result.golden.cases} cases × {cfg.repeats} repeats = "
        f"{result.golden.cases * cfg.repeats} case-runs",
        f"  security  {result.security.cases} cases × {cfg.repeats} repeats = "
        f"{result.security.cases * cfg.repeats} case-runs",
        "  judge     none (deterministic scoring, no API key needed)",
        f"  budget    ${budget:g} per gate run (fail-closed: any reported spend stops the run)",
        f"  gates     {', '.join(cfg.gates)}",
    ]
    lines += [f"warning: {w}" for w in warnings]
    config_arg = "" if root.resolve() == Path.cwd().resolve() else f" --config {root / CONFIG}"
    lines += [
        "",
        "Next:",
        "  1. Postgres for the gate's runs (DATABASE_URL, default "
        "postgresql://agentgate:agentgate@localhost:5433/agentgate), for example:",
        f"       {POSTGRES_HINT}",
        f"  2. agentgate run --version HEAD{config_arg}",
        "  3. Commit the files, then check the setup: agentgate doctor"
        + ("" if not config_arg else f" --repo {root}"),
        "  4. Replace the sample cases with your agent's (agentgate dataset validate FILE).",
    ]
    return lines


def init(
    directory: Annotated[
        Path, typer.Argument(help="Where to write the files (created if missing).")
    ] = Path("."),
    agent_url: Annotated[
        str | None,
        typer.Option("--agent-url", help="Your running agent's run endpoint (POST)."),
    ] = None,
    agent_command: Annotated[
        str | None,
        typer.Option(
            "--agent-command",
            help='Command that starts your agent, e.g. "python agent.py --port {port}". '
            "AgentGate runs it on a free port for each gate run.",
        ),
    ] = None,
    prompt_file: Annotated[
        str,
        typer.Option("--prompt-file", help="Your agent's system prompt (prompt-leak check)."),
    ] = "prompt.md",
    code_path: Annotated[
        list[str] | None,
        typer.Option(
            "--code-path",
            help="A file or directory of the agent, part of the version id (repeatable). "
            "Default: the files named in --agent-command, plus the prompt file.",
        ),
    ] = None,
) -> None:
    """Scaffold agentgate.yaml (HTTP agent, no judge, $0), sample datasets and a CI workflow.

    Never overwrites a file. Ends with a dry run: the config is loaded and the datasets are
    validated, without starting the agent.
    """
    opts = InitOptions(agent_url, agent_command, prompt_file, tuple(code_path or ()))
    if directory.exists() and not directory.is_dir():
        typer.echo(f"error: {directory} is not a directory", err=True)
        raise typer.Exit(2)
    try:
        p = plan(directory, opts)
    except InitUsageError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    directory.mkdir(parents=True, exist_ok=True)
    try:
        written = write(directory, p)
    except FilesExistError as exc:
        typer.echo("error: these files exist already, nothing was written:", err=True)
        for rel in exc.existing:
            typer.echo(f"  {rel}", err=True)
        typer.echo("Move them away or run init in another directory.", err=True)
        raise typer.Exit(1) from None
    try:
        lines = _summary(directory, written, p.warnings)
    except ConfigError as exc:
        typer.echo(f"error: the generated setup doesn't load: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo("\n".join(lines))


def register(app: typer.Typer) -> None:
    app.command("init")(init)
