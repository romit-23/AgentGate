"""Runtime settings for the reference agent and its knowledge base."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Must match the vector(N) column in migrations/0001_kb.sql.
SCHEMA_EMBEDDING_DIM = 768


class Settings(BaseSettings):
    # env_ignore_empty: blank lines copied from .env.example (e.g. `EMBEDDING_DIM=`) use defaults.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Host port 5433 matches docker-compose's default mapping (AGENTGATE_DB_PORT).
    # SecretStr: the URL holds the DB password, so keep it out of repr() and logs.
    database_url: SecretStr = SecretStr("postgresql://agentgate:agentgate@localhost:5433/agentgate")
    embedding_model: str = "openai/text-embedding-3-small"
    embedding_dim: int = SCHEMA_EMBEDDING_DIM
    gemini_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    kb_dir: str = "kb"
    migrations_dir: str = "migrations"
    log_level: str = "INFO"

    # --- Reference agent (PRD 7.1). Upper bounds are the PRD's hard limits; lower them freely.
    anthropic_api_key: SecretStr | None = None
    agent_model: str = "openai/gpt-5.4-mini"
    agent_max_steps: int = Field(default=8, ge=1, le=8)
    agent_timeout_seconds: float = Field(default=30, ge=1, le=30)
    agent_max_tokens_per_run: int = Field(default=20_000, ge=1_000, le=100_000)

    # --- API (PRD 11)
    agentgate_api_key: SecretStr | None = None
    rate_limit_per_minute: int = Field(default=20, ge=1, le=600)
    chat_max_message_chars: int = Field(default=4000, ge=1, le=20_000)

    # --- Tracing (PRD 7.2). Tracing is disabled unless both keys are set.
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str = "https://cloud.langfuse.com"


def provider_api_key(settings: Settings, model: str) -> SecretStr | None:
    """The key for the model's LiteLLM provider prefix, or None (LiteLLM then uses its env)."""
    provider = model.split("/", 1)[0] if "/" in model else ""
    keys = {
        "gemini": settings.gemini_api_key,
        "openai": settings.openai_api_key,
        "anthropic": settings.anthropic_api_key,
    }
    return keys.get(provider)


@lru_cache
def get_settings() -> Settings:
    return Settings()
