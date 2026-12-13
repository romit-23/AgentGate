"""`agent.http` in agentgate.yaml: how the HTTP adapter reaches an agent (docs/http-adapter.md).

Secrets never live here: `headers_from_env` names environment variables, read at runtime.
"""

from __future__ import annotations

import ipaddress
import re
from pathlib import PurePosixPath
from typing import Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PORT_PLACEHOLDER = "{port}"
_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")  # RFC 9110 token
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


# The runner's and the gate's own secrets: never forwarded to the agent as a header.
_GATE_SECRETS = frozenset(
    {
        "DATABASE_URL",
        "AGENTGATE_DATABASE_URL",
        "WEB_DATABASE_URL",
        "AGENTGATE_API_KEY",
        "AGENTGATE_ADMIN_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "ANTHROPIC_API_KEY",
    }
)


def _host(url: str) -> str:
    """Hostname of an http(s) URL ({port} allowed); ValueError if it isn't one."""
    parts = urlsplit(url.replace(PORT_PLACEHOLDER, "1"))
    if parts.scheme not in ("http", "https"):
        raise ValueError("must be an http:// or https:// URL")
    _ = parts.port  # raises ValueError on a malformed port
    if not parts.hostname:
        raise ValueError("must include a host")
    return parts.hostname


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class HttpAgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str
    version_url: str | None = None
    # Static version label, for agents without a /version endpoint.
    version: str | None = None
    model: str | None = None
    # Files whose content is part of the version id, relative to the version's tree.
    code_paths: list[str] = Field(default_factory=list)
    # argv (no shell). AgentGate starts it on a free loopback port and stops it afterwards.
    command: list[str] | None = Field(default=None, min_length=1)
    ready_timeout_s: float = Field(default=30.0, gt=0, le=600)
    timeout_s: float = Field(default=60.0, gt=0, le=3600)
    max_response_bytes: int = Field(default=1024 * 1024, gt=0, le=64 * 1024 * 1024)
    headers_from_env: dict[str, str] = Field(default_factory=dict)

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        _host(value)
        return value

    @field_validator("version_url")
    @classmethod
    def _version_url(cls, value: str | None) -> str | None:
        if value is not None:
            _host(value)
        return value

    @field_validator("command")
    @classmethod
    def _argv(cls, value: list[str] | None) -> list[str] | None:
        if value is not None and not value[0].strip():
            raise ValueError("command[0] must name a program")
        return value

    @field_validator("code_paths")
    @classmethod
    def _relative(cls, value: list[str]) -> list[str]:
        for path in value:
            pure = PurePosixPath(path)
            if not path.strip() or pure.is_absolute() or ".." in pure.parts or "\\" in path:
                raise ValueError(f"code path {path!r} must be relative, inside the agent's tree")
        return value

    @field_validator("headers_from_env")
    @classmethod
    def _headers(cls, value: dict[str, str]) -> dict[str, str]:
        for header, env in value.items():
            if not _HEADER_NAME.match(header):
                raise ValueError(f"invalid header name {header!r}")
            if not _ENV_NAME.match(env):
                raise ValueError(f"{header}: {env!r} is not an environment variable name")
            if env in _GATE_SECRETS or env.startswith(("ACTIONS_", "GITHUB_")):
                raise ValueError(
                    f"{header}: {env} is a CI or gate secret and is never sent to the agent; "
                    "use a variable of its own (e.g. AGENT_AUTH_HEADER)"
                )
        return value

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.version_url is None and not self.version:
            raise ValueError("set version_url or version, so the version id stays traceable")
        urls = [u for u in (self.url, self.version_url) if u is not None]
        if self.command is None:
            if any(PORT_PLACEHOLDER in u for u in urls):
                raise ValueError("{port} in a URL needs a command (AgentGate picks the port)")
        else:
            for u in urls:
                if not _is_loopback(_host(u)):
                    raise ValueError(f"with a command, {u} must point at a loopback host")
                if PORT_PLACEHOLDER not in u:
                    # AgentGate picks the port and passes it as PORT: a fixed port in the URL
                    # would never reach the agent it started.
                    raise ValueError(f"with a command, {u} must use {PORT_PLACEHOLDER} as its port")
        return self
