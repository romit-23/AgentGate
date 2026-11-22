from __future__ import annotations

import pytest

from agents.research_assistant.settings import SCHEMA_EMBEDDING_DIM, Settings


def test_empty_env_values_fall_back_to_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    # .env copied from .env.example has blank lines like `EMBEDDING_DIM=`.
    monkeypatch.setenv("EMBEDDING_DIM", "")
    monkeypatch.setenv("EMBEDDING_MODEL", "")
    settings = Settings(_env_file=None)
    assert settings.embedding_dim == SCHEMA_EMBEDDING_DIM
    assert settings.embedding_model == "gemini/gemini-embedding-2"


def test_env_overrides_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db:5432/x")
    assert Settings(_env_file=None).database_url.get_secret_value() == "postgresql://u:p@db:5432/x"


def test_database_password_not_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:hunter2@db:5432/x")
    settings = Settings(_env_file=None)
    assert "hunter2" not in repr(settings)
    assert "hunter2" not in str(settings.model_dump())
