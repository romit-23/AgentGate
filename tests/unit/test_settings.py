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


def test_agent_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    # litellm loads .env into os.environ on import, so clear what this test checks.
    for name in (
        "AGENT_MODEL",
        "AGENT_MAX_STEPS",
        "AGENT_TIMEOUT_SECONDS",
        "AGENT_MAX_TOKENS_PER_RUN",
        "CHAT_MAX_MESSAGE_CHARS",
        "RATE_LIMIT_PER_MINUTE",
    ):
        monkeypatch.delenv(name, raising=False)
    s = Settings(_env_file=None)
    assert s.agent_model == "gemini/gemini-3.5-flash-lite"
    assert s.agent_max_steps == 8
    assert s.agent_timeout_seconds == 30
    assert s.agent_max_tokens_per_run == 20_000
    assert s.chat_max_message_chars == 4000
    assert s.rate_limit_per_minute == 20


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("AGENT_MAX_STEPS", "9"),
        ("AGENT_MAX_STEPS", "0"),
        ("AGENT_TIMEOUT_SECONDS", "31"),
        ("AGENT_TIMEOUT_SECONDS", "0"),
        ("AGENT_MAX_TOKENS_PER_RUN", "999"),
        ("AGENT_MAX_TOKENS_PER_RUN", "100001"),
        ("RATE_LIMIT_PER_MINUTE", "0"),
        ("CHAT_MAX_MESSAGE_CHARS", "20001"),
    ],
)
def test_agent_limits_out_of_bounds_rejected(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name.lower()):
        Settings(_env_file=None)


def test_api_keys_are_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-sentinel")
    monkeypatch.setenv("AGENTGATE_API_KEY", "ag-sentinel")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-sentinel")
    s = Settings(_env_file=None)
    for sentinel in ("sk-ant-sentinel", "ag-sentinel", "sk-lf-sentinel"):
        assert sentinel not in repr(s)
