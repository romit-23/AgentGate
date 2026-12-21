"""v0.3 wiring in cli.py and config.py: new commands, `agent.http`, the HTTP adapter factory and
the judge-free scorer."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from agentgate import cli
from agentgate.adapters.http import HttpAdapter
from agentgate.config import ConfigError, load_config
from agentgate.scorers.factory import DeterministicGoldenScorer
from agentgate.settings import GateSettings

REPO = Path(__file__).resolve().parents[2]
DETERMINISTIC = REPO / "examples" / "configs" / "deterministic.yaml"
HTTP_ADAPTER = "agentgate.adapters.http:HttpAdapter"
HTTP_AGENT = {"adapter": HTTP_ADAPTER, "http": {"url": "http://127.0.0.1:9/run", "version": "v1"}}


def _write(tmp_path: Path, agent: dict[str, Any]) -> Path:
    raw = yaml.safe_load(DETERMINISTIC.read_text(encoding="utf-8"))
    raw["agent"] = agent
    raw["dataset"] = str((DETERMINISTIC.parent / raw["dataset"]).resolve())
    raw.pop("security_suite", None)
    raw.pop("security", None)
    raw["gates"].pop("security_pass_rate", None)
    path = tmp_path / "agentgate.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return path


def _plan(tmp_path: Path) -> cli.RunPlan:
    return cli._prepare(
        _write(tmp_path, HTTP_AGENT),
        repeats=1,
        limit=1,
        concurrency=1,
        git_sha_override="0" * 40,
        agent_root=tmp_path,
    )


@pytest.mark.parametrize("command", ["dataset", "doctor", "power", "edge-test"])
def test_new_commands_are_registered(command: str) -> None:
    result = CliRunner().invoke(cli.app, [command, "--help"])
    assert result.exit_code == 0, result.output


def test_http_adapter_requires_its_section(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="agent.http is required"):
        load_config(_write(tmp_path, {"adapter": HTTP_ADAPTER}), settings=GateSettings())


def test_http_section_only_with_the_http_adapter(tmp_path: Path) -> None:
    agent = {"adapter": "x.y:Z", "http": HTTP_AGENT["http"]}
    with pytest.raises(ConfigError, match="only used with"):
        load_config(_write(tmp_path, agent), settings=GateSettings())


def test_adapter_factory_builds_the_http_adapter_from_the_plan(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    assert isinstance(
        cli.adapter_factory(plan.adapter_cls, pool_max_size=2, plan=plan), HttpAdapter
    )
    with pytest.raises(ConfigError, match="needs the run plan"):
        cli.adapter_factory(HttpAdapter, pool_max_size=2)


def test_judge_free_scorer_builds_no_judge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(**_: Any) -> Any:
        raise AssertionError("a judge was built with judge: none")

    monkeypatch.setattr(cli, "judge_factory", boom)
    monkeypatch.setattr(cli, "pii_judge_factory", boom)
    plan = _plan(tmp_path)
    assert plan.judge_fingerprint == "judge-none"
    assert isinstance(cli.scorer_factory(plan), DeterministicGoldenScorer)
