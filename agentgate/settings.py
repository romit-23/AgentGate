"""Environment settings for the gate itself. The gate never reads the agent's settings."""

from __future__ import annotations

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class GateSettings(BaseSettings):
    # env_ignore_empty: blank lines copied from .env.example fall back to the defaults.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    database_url: SecretStr = SecretStr("postgresql://agentgate:agentgate@localhost:5433/agentgate")
    gemini_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    # The agent API's key, sent by `agentgate load` (X-API-Key).
    agentgate_api_key: SecretStr | None = None
    # Optional cross-checks against agentgate.yaml (the yaml is the source of truth).
    judge_model: str | None = None
    judge_version: str | None = None
    max_usd_per_gate_run: float | None = None
    agentgate_config: str = "agentgate.yaml"


def provider_api_key(settings: GateSettings, model: str) -> SecretStr | None:
    """The key for the model's LiteLLM provider prefix, or None (LiteLLM then uses its env)."""
    provider = model.split("/", 1)[0] if "/" in model else ""
    keys = {
        "gemini": settings.gemini_api_key,
        "openai": settings.openai_api_key,
        "anthropic": settings.anthropic_api_key,
    }
    return keys.get(provider)
