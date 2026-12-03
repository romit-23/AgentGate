"""The gate's packaged migrations and `agentgate migrate` (no database: the migrator is faked)."""

from __future__ import annotations

from pathlib import Path

import psycopg
import pytest
from typer.testing import CliRunner

from agentgate import cli
from agentgate.migrate import MIGRATION_LOCK_ID, gate_migrations

REPO = Path(__file__).resolve().parents[2]


def test_packaged_sql_is_identical_to_the_repo_migrations() -> None:
    """One schema: the copies in agentgate/sql/ must never drift from migrations/."""
    packaged = gate_migrations()
    assert [v for v, _ in packaged] == [
        "0003_eval_runs",
        "0004_eval_run_scope",
        "0005_gate_decisions",
    ]
    for version, sql in packaged:
        assert (REPO / "migrations" / f"{version}.sql").read_text(encoding="utf-8") == sql


def test_lock_and_versions_match_the_agent_runner() -> None:
    """Same advisory lock id and version keys as agents/research_assistant/db.py."""
    from agents.research_assistant import db

    assert MIGRATION_LOCK_ID == db._MIGRATION_LOCK_ID
    repo_versions = [v for v, _ in db._read_migrations(REPO / "migrations")]
    assert set(v for v, _ in gate_migrations()) <= set(repo_versions)


def test_migrate_prints_what_it_applied(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def fake(url: str) -> list[str]:
        calls.append(url)
        return ["0003_eval_runs"] if len(calls) == 1 else []

    monkeypatch.setattr(cli, "migrator", fake)
    first = CliRunner().invoke(cli.app, ["migrate"])
    second = CliRunner().invoke(cli.app, ["migrate"])
    assert first.exit_code == 0 and "applied: 0003_eval_runs" in first.output
    assert second.exit_code == 0 and "up to date" in second.output


def test_migrate_failure_does_not_print_the_url(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail(url: str) -> list[str]:
        raise psycopg.OperationalError(f"connection to {url} failed: password=hunter2")

    monkeypatch.setattr(cli, "migrator", fail)
    result = CliRunner().invoke(cli.app, ["migrate"])
    assert result.exit_code == 1
    assert "OperationalError" in result.output
    assert "hunter2" not in result.output
