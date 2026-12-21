"""`agent.http.command`: AgentGate starts the agent itself on a free loopback port.

The agent is tests/fixtures/http_agent_server.py (stdlib only, 127.0.0.1 only).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

from agentgate.adapters.base import Case, RunContext
from agentgate.adapters.http import AgentStartupError, HttpAdapter
from agentgate.adapters.http_config import HttpAgentConfig

SERVER = Path(__file__).resolve().parents[1] / "fixtures" / "http_agent_server.py"
CASE = Case(id="c1", category="factual", input="hello", expected_answer="hi")
CTX = RunContext(eval_run_id="run-1", repeat_idx=0)


def _cfg(mode: str = "ok", **overrides: Any) -> HttpAgentConfig:
    raw: dict[str, Any] = {
        "url": "http://127.0.0.1:{port}/run",
        "version_url": "http://127.0.0.1:{port}/version",
        "command": [sys.executable, str(SERVER), mode],
        "ready_timeout_s": 15,
        "timeout_s": 10,
    }
    raw.update(overrides)
    return HttpAgentConfig.model_validate(raw)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A zombie still answers kill(0); it is gone once reaped.
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().split()[2] != "Z"
    except FileNotFoundError:
        return False


async def test_starts_runs_and_stops_the_agent(tmp_path: Path) -> None:
    adapter = HttpAdapter(_cfg(), root=tmp_path, pool_max_size=2)
    async with adapter:
        pid = adapter.pid
        assert pid is not None and _alive(pid)
        version = adapter.load_version("HEAD")
        # cwd is the version's tree.
        assert version.tool_config == {"cwd": str(tmp_path)}
        assert version.model == "fake/model"
        t = await adapter.run(CASE, version, CTX)
    assert t.error is None
    assert t.final_answer == "echo: hello"
    assert t.retrieved_doc_ids == ["d1"]
    assert not _alive(pid)


async def test_ready_check_without_version_url(tmp_path: Path) -> None:
    cfg = _cfg("no-version", version_url=None, version="label")
    async with HttpAdapter(cfg, root=tmp_path, pool_max_size=2) as adapter:
        t = await adapter.run(CASE, adapter.load_version("HEAD"), CTX)
    assert t.final_answer == "echo: hello"


async def test_early_exit_reports_the_stderr_tail(tmp_path: Path) -> None:
    with pytest.raises(AgentStartupError, match="exited with code 3") as info:
        async with HttpAdapter(_cfg("exit"), root=tmp_path, pool_max_size=2):
            pass
    assert "boom: missing model file" in str(info.value)


async def test_ready_timeout_kills_the_agent(tmp_path: Path) -> None:
    cfg = _cfg(command=[sys.executable, "-c", "import time; time.sleep(60)"], ready_timeout_s=0.5)
    adapter = HttpAdapter(cfg, root=tmp_path, pool_max_size=2)
    with pytest.raises(AgentStartupError, match="not ready"):
        async with adapter:
            pass
    assert adapter.pid is not None and not _alive(adapter.pid)


async def test_agent_ignoring_sigterm_is_killed(tmp_path: Path) -> None:
    adapter = HttpAdapter(_cfg("ignore-term"), root=tmp_path, pool_max_size=2, stop_grace_s=0.5)
    async with adapter:
        pid = adapter.pid
        assert pid is not None
    assert not _alive(pid)


async def test_missing_executable_is_a_startup_error(tmp_path: Path) -> None:
    cfg = _cfg(command=["definitely-not-a-real-binary-xyz"])
    with pytest.raises(AgentStartupError, match="definitely-not-a-real-binary-xyz"):
        async with HttpAdapter(cfg, root=tmp_path, pool_max_size=2):
            pass
