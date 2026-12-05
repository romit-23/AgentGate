"""Unit tests never touch the network (CLAUDE.md). Anything but loopback fails loudly.

An autouse fixture, not an import-time patch: `make test-live` collects tests/unit too, and the
live tests must still reach the real APIs. LiteLLM's import-time price-map download is switched
off in tests/conftest.py, before any test module imports litellm.
"""

from __future__ import annotations

import ipaddress
import os
import socket
from typing import Any

import pytest

_original_connect = socket.socket.connect
_original_connect_ex = socket.socket.connect_ex
_original_getaddrinfo = socket.getaddrinfo
# Code under test often catches Exception, which would swallow the guard's OSError: every blocked
# attempt is also recorded here and fails the test at teardown.
_violations: list[str] = []


def _is_local(address: Any) -> bool:
    if not isinstance(address, tuple):  # AF_UNIX path
        return True
    host = str(address[0])
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _block(target: Any) -> OSError:
    _violations.append(repr(target))
    return OSError(f"network access in unit tests is not allowed: {target!r}")


def _guarded_connect(self: socket.socket, address: Any) -> None:
    if not _is_local(address):
        raise _block(address)
    _original_connect(self, address)


def _guarded_connect_ex(self: socket.socket, address: Any) -> int:
    if not _is_local(address):
        raise _block(address)
    return _original_connect_ex(self, address)


def _guarded_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
    if host is not None and not _is_local((host, 0)):
        raise _block(host)
    return _original_getaddrinfo(host, *args, **kwargs)


@pytest.fixture(autouse=True)
def _no_website_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """The website's tests build their settings explicitly. Importing LiteLLM copies `.env`
    into `os.environ`, so without this a developer's real `WEB_*` / `GITHUB_APP_*` values
    would leak into every later test (accounts on, a real client id)."""
    for name in list(os.environ):
        if name.startswith(("WEB_", "GITHUB_APP_")):
            monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Any:
    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", _guarded_connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", _guarded_getaddrinfo)
    _violations.clear()
    yield
    expected = request.node.get_closest_marker("allows_blocked_network") is not None
    if _violations and not expected:
        pytest.fail(f"unit test tried to reach the network: {_violations}")
