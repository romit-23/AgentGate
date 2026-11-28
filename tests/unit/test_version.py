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


@pytest.fixture
def package(tmp_path: Path) -> Path:
    pkg = tmp_path / "pkg"
    (pkg / "tools").mkdir(parents=True)
    (pkg / "graph.py").write_text("GUARD = False\n", encoding="utf-8")
    (pkg / "tools" / "email.py").write_text("X = 1\n", encoding="utf-8")
    return pkg


def test_code_change_changes_version(prompts: Path, package: Path) -> None:
    before = build_version(_settings(), prompts, package)
    (package / "graph.py").write_text("GUARD = True\n", encoding="utf-8")
    after = build_version(_settings(), prompts, package)
    assert after.version_id != before.version_id
    assert after.code_hash != before.code_hash
    assert after.prompt_hashes == before.prompt_hashes  # only the code moved


def test_new_or_moved_module_changes_version(prompts: Path, package: Path) -> None:
    base = build_version(_settings(), prompts, package).version_id
    (package / "tools" / "extra.py").write_text("", encoding="utf-8")
    added = build_version(_settings(), prompts, package).version_id
    assert added != base
    (package / "tools" / "extra.py").rename(package / "extra.py")
    assert build_version(_settings(), prompts, package).version_id not in (base, added)


def test_bytecode_and_non_python_files_do_not_count(prompts: Path, package: Path) -> None:
    base = build_version(_settings(), prompts, package).version_id
    (package / "__pycache__").mkdir()
    (package / "__pycache__" / "graph.cpython-312.pyc").write_bytes(b"\x00")
    (package / "notes.txt").write_text("hi", encoding="utf-8")
    assert build_version(_settings(), prompts, package).version_id == base


def test_repo_version_has_a_code_hash() -> None:
    from agents.research_assistant.version import code_hash

    version = build_version(_settings())
    assert version.code_hash == code_hash()
    assert re.fullmatch(r"[0-9a-f]{64}", version.code_hash or "")
