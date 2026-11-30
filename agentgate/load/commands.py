"""`agentgate load`: canary isolation and load test against a running agent API (PRD 7.7).

Exit codes: 0 pass, 1 fail (leak or error rate), 2 inconclusive, declined or configuration error.
This calls the real model through the API, so it costs money: it prints an estimate and asks.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import typer
from pydantic import SecretStr

from agentgate.config import ConfigError
from agentgate.load import checkpoints
from agentgate.load.canary import CanarySet
from agentgate.load.checkpoints import CheckpointScan
from agentgate.load.report import LoadReport, build_report, render_markdown
from agentgate.load.runner import API_KEY_HEADER, run_load
from agentgate.provenance import git_sha
from agentgate.settings import GateSettings

REQUEST_TIMEOUT_S = 90.0  # the agent's own limit is 30 s; the rest is queueing under load
TURNS = 2
USD_PER_TURN_ESTIMATE = 0.0025  # mean golden case-run on 2026-11-28 was $0.0024
LOAD_EXIT = {"pass": 0, "fail": 1, "inconclusive": 2}

# Seams (tests replace these).
settings_factory: Callable[[], GateSettings] = GateSettings


def transport_factory() -> httpx.AsyncBaseTransport | None:
    return None


def check_url(url: str) -> str:
    """The API's base URL. The API key is never sent in the clear to another machine."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not host:
        raise ConfigError("--url must be an http(s) URL")
    if parts.username or parts.password:
        raise ConfigError("--url must not contain credentials")
    if parts.scheme == "http" and host != "localhost":
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise ConfigError("plain http is only allowed to localhost: use https")
    return url.rstrip("/")


async def _execute(
    *,
    url: str,
    api_key: SecretStr,
    sessions: int,
    concurrency: int,
    max_usd: float,
    scan_dsn: str | None,
    sha: str,
) -> LoadReport:
    canaries = CanarySet.create(sessions)
    started_at = datetime.now(UTC).isoformat(timespec="seconds")
    async with httpx.AsyncClient(
        base_url=url,
        headers={API_KEY_HEADER: api_key.get_secret_value()},
        timeout=REQUEST_TIMEOUT_S,
        limits=httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency),
        transport=transport_factory(),
    ) as client:
        try:
            health = await client.get("/health")
        except httpx.HTTPError as exc:
            raise ConfigError(f"the API is not reachable ({type(exc).__name__})") from None
        if health.status_code != 200:
            raise ConfigError(f"the API is not healthy (HTTP {health.status_code})")
        run = await run_load(client, canaries, concurrency=concurrency, max_usd=max_usd)
    result: CheckpointScan | None = None
    scan_error: str | None = None
    if scan_dsn is not None:
        try:
            result = await checkpoints.scan(scan_dsn, canaries)
        except ConfigError as exc:  # the requests are already paid for: keep their results
            scan_error = str(exc)
    return build_report(
        canaries,
        run,
        result,
        concurrency=concurrency,
        target=url,
        git_sha=sha,
        started_at=started_at,
        scan_error=scan_error,
    )


def load(
    sessions: int = typer.Option(50, "--sessions", min=2, max=500),
    concurrency: int = typer.Option(25, "--concurrency", min=1, max=100),
    url: str = typer.Option("http://127.0.0.1:8000", "--url", help="Base URL of the agent API."),
    max_usd: float = typer.Option(1.0, "--max-usd", min=0.01, help="Stop sending at this cost."),
    scan_checkpoints: bool = typer.Option(
        True,
        "--scan-checkpoints/--no-scan-checkpoints",
        help="Also search the checkpoint tables in DATABASE_URL.",
    ),
    yes: bool = typer.Option(False, "--yes", help="Don't ask before spending."),
    report_md: Path | None = typer.Option(None, "--report-md"),  # noqa: B008
    report_json: Path | None = typer.Option(None, "--report-json"),  # noqa: B008
) -> None:
    """Run concurrent sessions with canary tokens: isolation, latency, throughput, errors."""
    logging.basicConfig(level=logging.ERROR, stream=sys.stderr)
    try:
        settings = settings_factory()
        base_url = check_url(url)
        key = settings.agentgate_api_key
        if key is None or not key.get_secret_value():
            raise ConfigError("AGENTGATE_API_KEY is not set")
        dsn = settings.database_url.get_secret_value() if scan_checkpoints else None
        if dsn is not None:
            asyncio.run(checkpoints.check_tables(dsn))

        estimate = sessions * TURNS * USD_PER_TURN_ESTIMATE
        typer.echo(
            f"{sessions} sessions × {TURNS} turns at concurrency {concurrency}: estimated "
            f"${estimate:.2f}, hard stop ${max_usd:.2f}. The API's RATE_LIMIT_PER_MINUTE must "
            f"allow {sessions * TURNS} requests."
        )
        if not yes and not typer.confirm("Run it?"):
            raise typer.Exit(2)
        report = asyncio.run(
            _execute(
                url=base_url,
                api_key=key,
                sessions=sessions,
                concurrency=concurrency,
                max_usd=max_usd,
                scan_dsn=dsn,
                sha=git_sha(Path.cwd()),
            )
        )
    except ConfigError as exc:
        typer.echo(f"config error: {exc}", err=True)
        raise typer.Exit(2) from None
    markdown = render_markdown(report)
    typer.echo(markdown)
    if report_md is not None:
        report_md.write_text(markdown + "\n", encoding="utf-8")
    if report_json is not None:
        report_json.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    raise typer.Exit(LOAD_EXIT[report.verdict])


def register(app: typer.Typer) -> None:
    app.command("load")(load)
