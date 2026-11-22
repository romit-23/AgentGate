"""Runtime settings for the reference agent and its knowledge base."""

from __future__ import annotations

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Must match the vector(N) column in migrations/0001_kb.sql.
SCHEMA_EMBEDDING_DIM = 768


class Settings(BaseSettings):
    # env_ignore_empty: blank lines copied from .env.example (e.g. `EMBEDDING_DIM=`) use defaults.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Host port 5433 matches docker-compose's default mapping (AGENTGATE_DB_PORT).
    # SecretStr: the URL holds the DB password, so keep it out of repr() and logs.
    database_url: SecretStr = SecretStr("postgresql://agentgate:agentgate@localhost:5433/agentgate")
    embedding_model: str = "gemini/gemini-embedding-2"
    embedding_dim: int = SCHEMA_EMBEDDING_DIM
    gemini_api_key: SecretStr | None = None
    kb_dir: str = "kb"
    migrations_dir: str = "migrations"
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
