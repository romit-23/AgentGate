"""Settings of the web app itself (dashboard, API), separate from the agent's.

Everything in agents/research_assistant/ is hashed into the agent's version_id, so app-only
settings live here: changing them must not look like an agent change.
"""

from __future__ import annotations

import re
from urllib.parse import quote, urlparse

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TRACE_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


class AppSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # POST /api/runs. Unset: that endpoint answers 503 (the public deployment leaves it unset).
    agentgate_admin_key: SecretStr | None = None
    # False = dashboard-only (the public deployment): no migrations, agent, checkpointer or LLM
    # key; the chat and run-trigger routes answer 503 and the database can be read-only.
    agentgate_serve_agent: bool = True
    # Key rate limits on the Fly-Client-IP header. Only behind Fly's proxy, which sets it: anywhere
    # else a client could send any value and get a fresh rate-limit bucket per request.
    agentgate_trust_fly_client_ip: bool = False
    langfuse_host: str = "https://cloud.langfuse.com"
    # Not a secret. Set it to link failing cases to their Langfuse traces (a login is needed).
    langfuse_project_id: str | None = None

    @field_validator("langfuse_host")
    @classmethod
    def _https_host(cls, value: str) -> str:
        url = urlparse(value)
        local = url.hostname in {"localhost", "127.0.0.1"}
        if (
            url.scheme not in ("https", "http")
            or not url.hostname
            or (url.scheme == "http" and not local)
        ):
            raise ValueError("LANGFUSE_HOST must be an https URL (http only for localhost)")
        return value.rstrip("/")

    @field_validator("langfuse_project_id")
    @classmethod
    def _project_id(cls, value: str | None) -> str | None:
        if value is not None and not PROJECT_ID.fullmatch(value):
            raise ValueError("LANGFUSE_PROJECT_ID must be letters, digits, '-' or '_'")
        return value

    def trace_url(self, trace_id: str | None) -> str | None:
        """A link to the trace in Langfuse, or None when no project id is set."""
        if not self.langfuse_project_id or not trace_id or not TRACE_ID.fullmatch(trace_id):
            return None
        project = quote(self.langfuse_project_id, safe="")
        return f"{self.langfuse_host}/project/{project}/traces/{quote(trace_id, safe='')}"
