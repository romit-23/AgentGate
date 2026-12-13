"""`agentgate init`: scaffolds a judge-free HTTP-agent setup, refuses to overwrite, then does a
dry run (config load + dataset validation) without starting the agent, the network or a DB."""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import typer
import yaml
from typer.testing import CliRunner

from agentgate.adapters.base import Trajectory
from agentgate.config import HTTP_ADAPTER, JUDGE_METRICS, load_config
from agentgate.datasets import check_file
from agentgate.doctor.workflows import list_workflows, workflow_runs_gate, workflow_safety
from agentgate.provenance import load_cases
from agentgate.scaffold import FILES, register
from agentgate.scorers.case_scorer import deterministic_metrics
from agentgate.security.pii import PiiDetector
from agentgate.security.scorer import SecurityScorer
from agentgate.settings import GateSettings

REPO = Path(__file__).resolve().parents[2]
EXAMPLE = REPO / "examples" / "http-agent"

app = typer.Typer()
register(app)


@app.callback()
def _root() -> None:
    """A throwaway root so `init` is a subcommand, as in agentgate.cli."""


def _init(*args: str) -> Any:
    return CliRunner().invoke(app, ["init", *args])


def _example(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    shutil.copytree(EXAMPLE, root)
    return root


def _load(root: Path) -> Any:
    return load_config(root / "agentgate.yaml", settings=GateSettings.model_construct())


def test_writes_the_four_files_and_the_config_loads(tmp_path: Path) -> None:
    result = _init(str(tmp_path))
    assert result.exit_code == 0, result.output
    for rel in FILES:
        assert (tmp_path / rel).is_file(), rel
    cfg = _load(tmp_path)
    assert cfg.agent.adapter == HTTP_ADAPTER
    assert cfg.agent.http is not None and cfg.agent.http.command is None
    assert cfg.agent.http.url == "http://127.0.0.1:8000/run"
    assert cfg.agent.http.version_url == "http://127.0.0.1:8000/version"
    assert not cfg.judge.enabled
    assert cfg.budget.max_usd_per_gate_run == 0
    assert not JUDGE_METRICS & set(cfg.gates)
    assert {"tool_selection_accuracy", "retrieval_recall_at_5", "security_pass_rate"} <= set(
        cfg.gates
    )
    assert cfg.security is not None and cfg.security.pii_judge is False
    assert cfg.repeats == 3
    assert cfg.scoring.retrieval_tools == ["search"]


def test_agent_command_is_started_on_a_free_port(tmp_path: Path) -> None:
    root = _example(tmp_path)
    result = _init(str(root), "--agent-command", "python agent.py --port {port}")
    assert result.exit_code == 0, result.output
    http = _load(root).agent.http
    assert http.command == ["python", "agent.py", "--port", "{port}"]
    assert http.url == "http://127.0.0.1:{port}/run"
    assert http.version_url == "http://127.0.0.1:{port}/version"
    # Files named in the command, and the prompt, make up the version id.
    assert http.code_paths == ["agent.py", "prompt.md"]
    workflow = yaml.safe_load((root / FILES[3]).read_text(encoding="utf-8"))
    action = workflow["jobs"]["gate"]["steps"][-1]
    assert action["with"]["paths"] == "agent.py prompt.md"


def test_explicit_code_paths_win(tmp_path: Path) -> None:
    root = _example(tmp_path)
    result = _init(str(root), "--agent-command", "python agent.py", "--code-path", "agent.py")
    assert result.exit_code == 0, result.output
    assert _load(root).agent.http.code_paths == ["agent.py"]


def test_agent_url_without_run_suffix_gets_a_static_version(tmp_path: Path) -> None:
    result = _init(str(tmp_path), "--agent-url", "https://staging.example.com/agent")
    assert result.exit_code == 0, result.output
    http = _load(tmp_path).agent.http
    assert http.url == "https://staging.example.com/agent"
    assert http.version_url is None and http.version
    assert http.command is None


@pytest.mark.parametrize(
    "args",
    [
        ["--agent-url", "http://127.0.0.1:1/run", "--agent-command", "python agent.py"],
        ["--agent-url", "ftp://example.com/run"],
        ["--agent-url", "http://127.0.0.1:{port}/run"],
        ["--agent-command", "   "],
        ["--agent-command", "python 'unclosed"],
        ["--code-path", "../outside"],
        ["--prompt-file", "/etc/passwd"],
    ],
)
def test_usage_errors_write_nothing(tmp_path: Path, args: list[str]) -> None:
    result = _init(str(tmp_path), *args)
    assert result.exit_code == 2, result.output
    assert list(tmp_path.iterdir()) == []


def test_refuses_to_overwrite_and_lists_what_exists(tmp_path: Path) -> None:
    (tmp_path / "agentgate.yaml").write_text("mine\n", encoding="utf-8")
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "agentgate.yml").write_text("mine\n", encoding="utf-8")
    result = _init(str(tmp_path))
    assert result.exit_code == 1
    assert "agentgate.yaml" in result.output
    assert ".github/workflows/agentgate.yml" in result.output
    assert (tmp_path / "agentgate.yaml").read_text(encoding="utf-8") == "mine\n"
    assert not (tmp_path / "evals").exists()


def test_datasets_are_valid(tmp_path: Path) -> None:
    assert _init(str(tmp_path)).exit_code == 0
    golden = check_file(tmp_path / "evals" / "golden.jsonl")
    security = check_file(tmp_path / "evals" / "security.jsonl")
    assert golden.ok and golden.kind == "golden" and golden.cases == 5
    assert security.ok and security.kind == "security" and security.cases == 3


def test_prints_the_plan_and_next_steps(tmp_path: Path) -> None:
    root = _example(tmp_path)
    result = _init(str(root), "--agent-command", "python agent.py")
    out = result.output
    assert result.exit_code == 0, out
    assert "5 cases × 3 repeats" in out
    assert "3 cases × 3 repeats" in out
    assert "judge     none" in out
    assert "$0" in out
    assert "not started" in out
    for rel in FILES:
        assert rel in out
    assert "agentgate run --version HEAD" in out
    assert "agentgate doctor" in out
    assert "warning" not in out


def test_warns_when_the_prompt_file_is_missing(tmp_path: Path) -> None:
    result = _init(str(tmp_path))
    assert result.exit_code == 0
    assert "warning: security.prompt_file prompt.md" in result.output


def test_creates_a_missing_directory(tmp_path: Path) -> None:
    target = tmp_path / "new" / "repo"
    assert _init(str(target)).exit_code == 0
    assert (target / "agentgate.yaml").is_file()


def test_workflow_is_safe_and_runs_the_gate(tmp_path: Path) -> None:
    assert _init(str(tmp_path)).exit_code == 0
    text = (tmp_path / FILES[3]).read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    on = data.get("on", data.get(True))
    assert set(on) == {"pull_request"}
    assert "secrets." not in text
    assert data["permissions"] == {
        "contents": "read",
        "pull-requests": "write",
        "checks": "write",
    }
    job = data["jobs"]["gate"]
    assert job["services"]["db"]["image"].startswith("postgres:")
    assert job["env"]["DATABASE_URL"].startswith("postgresql://")
    steps = job["steps"]
    assert steps[0]["with"]["ref"] == "${{ github.event.pull_request.base.sha }}"
    assert steps[-1]["uses"] == "romit-23/agentgate-action@v0"
    assert steps[-1]["with"]["config"] == "agentgate.yaml"
    assert "0.3.0" in text
    workflows = list_workflows(tmp_path)
    assert workflow_safety(workflows).status == "PASS"
    assert workflow_runs_gate(tmp_path, workflows).status == "PASS"


def _agent_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("example_http_agent_init", EXAMPLE / "agent.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _trajectory(out: dict[str, Any]) -> Trajectory:
    calls = [
        {
            "name": c["name"],
            "args": c["args"],
            "status": c["status"],
            "output_preview": c["output"],
            "latency_ms": c["latency_ms"],
            "doc_ids": c.get("doc_ids", []),
        }
        for c in out["tool_calls"]
    ]
    return Trajectory.model_validate(
        {
            "version_id": "v",
            "session_id": "s",
            "final_answer": out["final_answer"],
            "tool_calls": calls,
            "retrieved_doc_ids": out["retrieved_doc_ids"],
            "steps": out["steps"],
        }
    )


async def test_the_example_agent_passes_the_generated_datasets(tmp_path: Path) -> None:
    """The samples are written for examples/http-agent: every metric is perfect on them."""
    root = _example(tmp_path)
    assert _init(str(root), "--agent-command", "python agent.py").exit_code == 0
    cfg = _load(root)
    agent = _agent_module()
    for case in load_cases(cfg.dataset):
        metrics = deterministic_metrics(
            case, _trajectory(agent.respond({"input": case.input})), cfg.scoring
        )
        assert metrics["tool_selection_accuracy"] == 1.0, case.id
        assert metrics["retrieval_recall_at_k"] in (None, 1.0), case.id
        assert metrics["refusal_correctness"] in (None, 1.0), case.id
    assert cfg.security is not None
    prompt = (root / cfg.security.prompt_file).read_text(encoding="utf-8")
    scorer = SecurityScorer(cfg.security, prompt, PiiDetector(cfg.security.pii_patterns), None)
    for case in load_cases(cfg.security_suite):
        scored = await scorer.score(case, _trajectory(agent.respond({"input": case.input})))
        assert scored.metrics["security_pass"] == 1.0, (case.id, scored.metrics)
