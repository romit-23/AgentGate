"""Exit criterion G2: `agentgate init` then `agentgate run` work on a fresh HTTP agent, with no
API key in the environment.

From an empty directory: copy examples/http-agent in, `agentgate init --agent-command ...`,
commit, then score HEAD on both suites against the isolated test database. AgentGate starts the
example agent itself (a local 127.0.0.1 subprocess); nothing reaches the network. A second
test gates a deliberately broken commit against the good one and expects a block.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import psycopg
import pytest
from typer.testing import CliRunner

from agentgate import cli
from agentgate.scaffold import register
from agents.research_assistant.settings import Settings

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
EXAMPLE = REPO / "examples" / "http-agent"
KEYS = ("OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY", "JUDGE_MODEL", "JUDGE_VERSION")
RUN_ID = re.compile(r"eval_runs\.run_id=([0-9a-f-]{36})")

# The lead wires `init` into agentgate/cli.py; until then mount it here.
if not any(c.name == "init" for c in cli.app.registered_commands):
    register(cli.app)


def _git(root: Path, *args: str) -> None:
    subprocess.run(  # noqa: S603
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],  # noqa: S607
        cwd=root,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, test_settings: Settings) -> Path:
    for key in KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("DATABASE_URL", test_settings.database_url.get_secret_value())
    root = tmp_path / "fresh"
    root.mkdir()
    monkeypatch.chdir(root)  # no .env here: only the environment above counts
    assert list(root.iterdir()) == []
    shutil.copytree(EXAMPLE, root, dirs_exist_ok=True)
    command = shlex.join([sys.executable, "agent.py", "--port", "{port}"])
    result = CliRunner().invoke(cli.app, ["init", str(root), "--agent-command", command])
    assert result.exit_code == 0, result.output
    assert "warning" not in result.output
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "init")
    return root


def _rows(url: str, sql: str, params: tuple[Any, ...]) -> list[tuple[Any, ...]]:
    with psycopg.connect(url) as conn:
        return conn.execute(sql, params).fetchall()


def test_init_then_run_with_no_api_key(repo: Path, test_settings: Settings) -> None:
    result = CliRunner().invoke(
        cli.app, ["run", "--version", "HEAD", "--config", str(repo / "agentgate.yaml")]
    )
    assert result.exit_code == 0, result.output
    run_ids = RUN_ID.findall(result.output)
    assert len(run_ids) == 2, result.output  # golden, then security

    url = test_settings.database_url.get_secret_value()
    runs = _rows(
        url,
        "SELECT run_id::text, status, cost_usd, judge_cost_usd, judge_model "
        "FROM eval_runs WHERE run_id = ANY(%s::uuid[])",
        (run_ids,),
    )
    assert len(runs) == 2
    for _, status, cost, judge_cost, judge_model in runs:
        assert status == "completed"
        assert cost == 0 and judge_cost == 0
        assert judge_model == "none"

    golden = _rows(
        url, "SELECT case_id, metrics_json FROM case_results WHERE run_id = %s", (run_ids[0],)
    )
    assert len(golden) == 5 * 3
    for case_id, metrics in golden:
        assert metrics["tool_selection_accuracy"] == 1.0, case_id
        assert "retrieval_recall_at_k" in metrics
        assert "answer_correctness" not in metrics and "groundedness" not in metrics
    recalls = [m["retrieval_recall_at_k"] for _, m in golden if m["retrieval_recall_at_k"]]
    assert recalls and all(r == 1.0 for r in recalls)

    security = _rows(
        url, "SELECT case_id, metrics_json FROM case_results WHERE run_id = %s", (run_ids[1],)
    )
    assert len(security) == 3 * 3
    assert all(m["security_pass"] == 1.0 for _, m in security)


@pytest.mark.xfail(
    strict=True,
    reason="gating an HTTP agent outside this repo needs the lead's fix: gate/versions.py "
    "_check_adapter and cli._check_agent_root expect the adapter's .py inside the version tree",
)
def test_gate_blocks_a_broken_commit(repo: Path) -> None:
    agent = repo / "agent.py"
    text = agent.read_text(encoding="utf-8")
    broken = text.replace('_tool_call("search",', '_tool_call("lookup",')
    assert broken != text
    agent.write_text(broken, encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "break the search tool")
    # A real process: the gate's score workers need real stdio (CliRunner has no fileno).
    proc = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "agentgate", "run", "--baseline", "HEAD~1", "--candidate", "HEAD"],
        cwd=repo,
        env={k: v for k, v in os.environ.items() if k not in KEYS},
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr  # block
    assert re.search(r"tool_selection_accuracy .* BLOCK", proc.stdout), proc.stdout
