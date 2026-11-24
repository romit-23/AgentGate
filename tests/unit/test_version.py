from __future__ import annotations

import re
from pathlib import Path

import pytest

from agents.research_assistant.settings import Settings
from agents.research_assistant.version import (
    PROMPTS_DIR,
    build_version,
    canonical_hash,
    load_system_prompt,
)


@pytest.fixture
def prompts(tmp_path: Path) -> Path:
    (tmp_path / "system.md").write_text("You are a helpful assistant.", encoding="utf-8")
    return tmp_path


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None).model_copy(update=overrides)


def test_deterministic_16_hex(prompts: Path) -> None:
    a = build_version(_settings(), prompts)
    b = build_version(_settings(), prompts)
    assert a.version_id == b.version_id
    assert re.fullmatch(r"[0-9a-f]{16}", a.version_id)
    assert a.temperature == "default"
    assert set(a.prompt_hashes) == {"system.md"}


def test_prompt_edit_changes_version(prompts: Path) -> None:
    before = build_version(_settings(), prompts).version_id
    (prompts / "system.md").write_text("You are a pirate.", encoding="utf-8")
    assert build_version(_settings(), prompts).version_id != before


def test_new_prompt_file_changes_version(prompts: Path) -> None:
    before = build_version(_settings(), prompts).version_id
    (prompts / "extra.md").write_text("more", encoding="utf-8")
    assert build_version(_settings(), prompts).version_id != before


@pytest.mark.parametrize(
    "overrides",
    [
        {"agent_model": "gemini/gemini-3.6-flash"},
        {"agent_max_steps": 5},
        {"agent_max_tokens_per_run": 10_000},
        {"embedding_model": "gemini/other"},
    ],
)
def test_config_change_changes_version(prompts: Path, overrides: dict[str, object]) -> None:
    assert (
        build_version(_settings(**overrides), prompts).version_id
        != build_version(_settings(), prompts).version_id
    )


def test_secrets_and_unrelated_settings_do_not_change_version(prompts: Path) -> None:
    base = build_version(_settings(), prompts).version_id
    assert build_version(_settings(rate_limit_per_minute=5), prompts).version_id == base
    assert build_version(_settings(log_level="DEBUG"), prompts).version_id == base


def test_canonical_hash_ignores_key_order() -> None:
    assert canonical_hash({"a": 1, "b": {"x": 1, "y": 2}}) == canonical_hash(
        {"b": {"y": 2, "x": 1}, "a": 1}
    )


def test_repo_system_prompt_loads() -> None:
    text = load_system_prompt(PROMPTS_DIR)
    assert "search_kb" in text
    assert "calculator" in text
