"""The HTTP adapter's config block (`agent.http` in agentgate.yaml)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from agentgate.adapters.http_config import HttpAgentConfig


def _cfg(**overrides: Any) -> HttpAgentConfig:
    raw: dict[str, Any] = {"url": "http://agent.test/run", "version": "v1"}
    raw.update(overrides)
    return HttpAgentConfig.model_validate(raw)


def test_defaults() -> None:
    cfg = _cfg()
    assert cfg.version_url is None
    assert cfg.code_paths == []
    assert cfg.command is None
    assert cfg.ready_timeout_s == 30
    assert cfg.timeout_s == 60
    assert cfg.max_response_bytes == 1024 * 1024
    assert cfg.headers_from_env == {}


def test_full_example_from_the_docs() -> None:
    cfg = HttpAgentConfig.model_validate(
        {
            "url": "http://127.0.0.1:{port}/run",
            "version_url": "http://127.0.0.1:{port}/version",
            "version": None,
            "model": None,
            "code_paths": ["agent/"],
            "command": ["python", "agent.py"],
            "ready_timeout_s": 30,
            "timeout_s": 60,
            "max_response_bytes": 1048576,
            "headers_from_env": {"Authorization": "AGENT_AUTH_HEADER"},
        }
    )
    assert cfg.command == ["python", "agent.py"]


def test_unknown_keys_are_rejected() -> None:
    with pytest.raises(ValidationError):
        _cfg(surprise=1)


def test_needs_version_url_or_version() -> None:
    with pytest.raises(ValidationError, match="version_url or version"):
        HttpAgentConfig.model_validate({"url": "http://agent.test/run"})
    assert HttpAgentConfig.model_validate(
        {"url": "http://agent.test/run", "version_url": "http://agent.test/version"}
    )


@pytest.mark.parametrize(
    "url", ["ftp://agent.test/run", "file:///etc/passwd", "agent.test/run", "http:///run", ""]
)
def test_url_must_be_http(url: str) -> None:
    with pytest.raises(ValidationError):
        _cfg(url=url)


def test_version_url_must_be_http() -> None:
    with pytest.raises(ValidationError):
        _cfg(version_url="gopher://agent.test/version")


def test_port_placeholder_needs_a_command() -> None:
    with pytest.raises(ValidationError, match="command"):
        _cfg(url="http://127.0.0.1:{port}/run")


@pytest.mark.parametrize("host", ["agent.test", "10.0.0.5", "0.0.0.0"])  # noqa: S104
def test_command_needs_a_loopback_host(host: str) -> None:
    with pytest.raises(ValidationError, match="loopback"):
        _cfg(url=f"http://{host}:{{port}}/run", command=["python", "a.py"])


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]"])
def test_command_accepts_loopback(host: str) -> None:
    cfg = _cfg(
        url=f"http://{host}:{{port}}/run",
        version_url=f"http://{host}:{{port}}/version",
        command=["python", "a.py"],
    )
    assert cfg.command == ["python", "a.py"]


def test_command_version_url_must_be_loopback_too() -> None:
    with pytest.raises(ValidationError, match="loopback"):
        _cfg(
            url="http://127.0.0.1:{port}/run",
            version_url="http://agent.test/version",
            command=["python", "a.py"],
        )


def test_command_must_not_be_empty() -> None:
    with pytest.raises(ValidationError):
        _cfg(url="http://127.0.0.1:{port}/run", command=[])


@pytest.mark.parametrize("path", ["/etc", "../other", "agent/../../x", ""])
def test_code_paths_stay_relative(path: str) -> None:
    with pytest.raises(ValidationError):
        _cfg(code_paths=[path])


@pytest.mark.parametrize(
    ("headers", "match"),
    [
        ({"Bad Header": "TOKEN"}, "header"),
        ({"Authorization": "not-an-env-name"}, "environment variable"),
    ],
)
def test_headers_from_env_names(headers: dict[str, str], match: str) -> None:
    with pytest.raises(ValidationError, match=match):
        _cfg(headers_from_env=headers)


@pytest.mark.parametrize("field", ["timeout_s", "ready_timeout_s", "max_response_bytes"])
def test_limits_must_be_positive(field: str) -> None:
    with pytest.raises(ValidationError):
        _cfg(**{field: 0})
