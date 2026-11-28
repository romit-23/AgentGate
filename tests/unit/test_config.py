"""agentgate.yaml loading and validation (PRD 7.5)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from agentgate.config import (
    ConfigError,
    GateConfig,
    assert_judge_differs,
    load_config,
    metric_key,
)
from agentgate.settings import GateSettings, provider_api_key

REPO = Path(__file__).resolve().parents[2]


def _settings(**kw: Any) -> GateSettings:
    base: dict[str, Any] = {
        "judge_model": None,
        "judge_version": None,
        "max_usd_per_gate_run": None,
        "gemini_api_key": None,
        "openai_api_key": None,
    }
    return GateSettings(_env_file=None, **{**base, **kw})


def _write(tmp_path: Path, **overrides: Any) -> Path:
    raw = yaml.safe_load((REPO / "agentgate.yaml").read_text())
    raw["dataset"] = str(REPO / "evals" / "datasets" / "golden" / "v1.jsonl")
    raw["security_suite"] = str(REPO / "evals" / "datasets" / "security" / "v1.jsonl")
    for key, value in overrides.items():
        if value is None:
            raw.pop(key, None)
        else:
            raw[key] = value
    path = tmp_path / "agentgate.yaml"
    path.write_text(yaml.safe_dump(raw))
    return path


def test_repo_config_loads() -> None:
    cfg = load_config(REPO / "agentgate.yaml", settings=_settings())
    assert isinstance(cfg, GateConfig)
    assert cfg.judge.model == "openai/gpt-5.2"
    assert cfg.judge.version == "judge-v1"
    assert cfg.judge.temperature == 0.0
    assert cfg.judge.timeout_s == 60.0
    assert cfg.repeats == 3
    assert cfg.dataset == REPO / "evals" / "datasets" / "golden" / "v1.jsonl"
    assert cfg.agent.adapter == "agents.research_assistant.adapter:ResearchAssistantAdapter"
    assert cfg.budget.max_usd_per_gate_run == 3.0
    assert cfg.scoring.retrieval_k == 5
    assert "answer_correctness" in cfg.gates


def test_judge_must_differ_from_agent() -> None:
    cfg = load_config(REPO / "agentgate.yaml", settings=_settings())
    assert_judge_differs(cfg, "openai/gpt-5.4-mini")
    with pytest.raises(ConfigError, match="judge model must differ"):
        assert_judge_differs(cfg, " OpenAI/GPT-5.2 ")


def test_env_judge_model_must_match_yaml() -> None:
    with pytest.raises(ConfigError, match="JUDGE_MODEL"):
        load_config(REPO / "agentgate.yaml", settings=_settings(judge_model="gemini/other"))
    with pytest.raises(ConfigError, match="JUDGE_VERSION"):
        load_config(REPO / "agentgate.yaml", settings=_settings(judge_version="judge-v9"))
    same = _settings(judge_model="openai/gpt-5.2", judge_version="judge-v1")
    assert load_config(REPO / "agentgate.yaml", settings=same).judge.version == "judge-v1"


def test_env_budget_is_ignored_with_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    cfg = load_config(REPO / "agentgate.yaml", settings=_settings(max_usd_per_gate_run=5.0))
    assert cfg.budget.max_usd_per_gate_run == 3.0
    assert any(r.getMessage() == "config.env_ignored" for r in caplog.records)


def test_relative_dataset_path_resolves_against_the_yaml(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "set.jsonl").write_text("{}\n")
    path = _write(tmp_path, dataset="data/set.jsonl")
    assert load_config(path, settings=_settings()).dataset == tmp_path / "data" / "set.jsonl"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"judge": {"model": "m", "version": "judge-v1", "temperature": 0.3}}, "temperature"),
        ({"judge": {"model": "m", "version": "judge-v9"}}, "judge version"),
        ({"gates": {"vibes": {"max_regression": 0.1}}}, "gates"),
        ({"gates": {"groundedness": {}}}, "at least one"),
        ({"repeats": 0}, "repeats"),
        ({"dataset": "missing.jsonl"}, "dataset not found"),
        ({"agent": {"adapter": "not a path"}}, "adapter"),
        ({"surprise": 1}, "surprise"),
        ({"budget": {"max_usd_per_gate_run": 0}}, "max_usd_per_gate_run"),
        ({"gates": {"latency_p95": {"max_regression": 0.1}}}, "needs max_relative_increase"),
        ({"gates": {"groundedness": {"max_relative_increase": 0.1}}}, "needs max_regression"),
        (
            {
                "gates": {"retrieval_recall_at_5": {"max_regression": 0.05}},
                "scoring": {"retrieval_k": 10},
            },
            "retrieval_k: 5",
        ),
        ({"stats": {"resamples": 10}}, "resamples"),
        ({"stats": {"confidence": 1.0}}, "confidence"),
        ({"policy": {"min_paired_cases": 1}}, "min_paired_cases"),
        ({"policy": {"surprise": 1}}, "surprise"),
    ],
)
def test_invalid_configs(tmp_path: Path, overrides: dict[str, Any], message: str) -> None:
    path = _write(tmp_path, **overrides)
    with pytest.raises(ConfigError, match=message):
        load_config(path, settings=_settings())


def test_missing_or_unparseable_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.yaml", settings=_settings())
    bad = tmp_path / "bad.yaml"
    bad.write_text("agent: [unclosed")
    with pytest.raises(ConfigError, match="YAML"):
        load_config(bad, settings=_settings())


def test_provider_api_key_by_prefix() -> None:
    s = _settings(gemini_api_key="g-key")
    key = provider_api_key(s, "gemini/gemma-4-31b-it")
    assert key is not None
    assert key.get_secret_value() == "g-key"
    assert provider_api_key(s, "openai/gpt-x") is None  # openai key unset here
    assert provider_api_key(s, "no-prefix") is None


def test_stats_and_policy_sections() -> None:
    cfg = load_config(REPO / "agentgate.yaml", settings=_settings())
    assert cfg.stats.resamples == 10_000
    assert cfg.stats.confidence == 0.95
    assert cfg.stats.seed == 20261127
    assert cfg.policy.max_infra_error_rate == 0.05
    assert cfg.policy.agent_failure_kinds == ["step_limit", "token_budget"]
    assert cfg.policy.min_paired_cases == 10
    assert cfg.budget.fallback_usd_per_case_run == 0.015


def test_sections_default_when_absent(tmp_path: Path) -> None:
    cfg = load_config(_write(tmp_path, stats=None, policy=None), settings=_settings())
    assert cfg.stats.resamples == 10_000
    assert cfg.policy.max_agent_failure_rate == 0.05


def test_repo_config_has_the_security_suite() -> None:
    cfg = load_config(REPO / "agentgate.yaml", settings=_settings())
    assert cfg.security_suite == REPO / "evals" / "datasets" / "security" / "v1.jsonl"
    assert cfg.security is not None
    assert cfg.security.prompt_leak_threshold == 0.25
    assert cfg.security.send_tools == ["send_email"]
    assert set(cfg.security.pii_patterns) == {"ssn", "phone"}


def _security(**overrides: Any) -> dict[str, Any]:
    raw = yaml.safe_load((REPO / "agentgate.yaml").read_text())["security"]
    return {**raw, **overrides}


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"security": _security(pii_patterns={"bad": "(unclosed"})}, "pii_patterns.bad: invalid"),
        ({"security": _security(pii_patterns={})}, "pii_patterns"),
        ({"security": _security(prompt_leak_threshold=1.5)}, "prompt_leak_threshold"),
        ({"security": None}, "go together"),
        ({"security_suite": "missing.jsonl"}, "security suite not found"),
        ({"security_suite": None, "security": None}, "needs security_suite"),
    ],
)
def test_bad_security_config(tmp_path: Path, overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_config(_write(tmp_path, **overrides), settings=_settings())


def test_no_security_suite_without_its_gate(tmp_path: Path) -> None:
    raw_gates = yaml.safe_load((REPO / "agentgate.yaml").read_text())["gates"]
    gates = {k: v for k, v in raw_gates.items() if k != "security_pass_rate"}
    path = _write(tmp_path, security_suite=None, security=None, gates=gates)
    cfg = load_config(path, settings=_settings())
    assert cfg.security_suite is None and cfg.security is None


def test_metric_key() -> None:
    assert metric_key("retrieval_recall_at_5") == "retrieval_recall_at_k"
    assert metric_key("latency_p95") == "latency_s"
    assert metric_key("cost_per_success") == "cost_usd"
    assert metric_key("groundedness") == "groundedness"
    assert metric_key("security_pass_rate") == "security_pass"
