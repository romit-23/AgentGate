"""Unit tests run offline: the guard in tests/unit/conftest.py blocks non-loopback connections."""

from __future__ import annotations

import os
import socket

import pytest


@pytest.mark.allows_blocked_network
def test_outbound_connections_are_blocked() -> None:
    with (
        socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s,
        pytest.raises(OSError, match="network access in unit tests"),
    ):
        s.connect(("185.199.110.133", 443))


def test_loopback_is_allowed() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        with socket.create_connection(server.getsockname(), timeout=1):
            pass


def test_litellm_uses_its_bundled_price_map() -> None:
    assert os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] == "True"


@pytest.mark.allows_blocked_network
def test_dns_lookups_are_blocked() -> None:
    with pytest.raises(OSError, match="network access in unit tests"):
        socket.getaddrinfo("example.com", 443)
    assert socket.getaddrinfo("localhost", 80)
