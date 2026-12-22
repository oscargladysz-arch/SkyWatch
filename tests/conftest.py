"""Shared pytest configuration (ARCHITECTURE.md §14).

Two autouse safety nets apply to every test:
- No network: a name lookup (`socket.getaddrinfo`) or a connection to a host that is not loopback raises
  `NetworkBlockedError`, so not even a DNS query leaves the machine. Use `httpx.MockTransport` and inject
  `clock` and `sleep` instead.
- Hermetic env: every name of `SECRET_ENV_VARS` and `PLAIN_ENV_VARS` (skywatch.config) is removed, so
  `Secrets.from_env()` and the live guard see only what a test sets explicitly, on a laptop, on a
  GitHub-hosted runner and under `act` alike.

The tests also run on their own settings, tests/fixtures/settings.yaml: `load_settings()` without a path reads that
file, so a change of config/settings.yaml fails no test. `tests/test_config.py` checks that the owner's file loads.
"""

from __future__ import annotations

import socket
from typing import Any

import pytest

from skywatch import config
from skywatch.config import PLAIN_ENV_VARS, SECRET_ENV_VARS
from tests.fixtures.core import TEST_SETTINGS_PATH

config.SETTINGS_PATH = TEST_SETTINGS_PATH  # before any test module is imported

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


class NetworkBlockedError(RuntimeError):
    """Raised when a test tries to resolve or reach a host that is not loopback."""


def _is_loopback(host: object) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    return host in _LOOPBACK


def _check(sock: socket.socket, address: object) -> None:
    if sock.family in (socket.AF_INET, socket.AF_INET6):
        host = address[0] if isinstance(address, tuple) else address
        if not _is_loopback(host):
            raise NetworkBlockedError(f"tests must not touch the network (connect to {address!r})")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo

    def connect(self: socket.socket, address: object) -> None:
        _check(self, address)
        return real_connect(self, address)

    def connect_ex(self: socket.socket, address: object) -> int:
        _check(self, address)
        return real_connect_ex(self, address)

    def getaddrinfo(host: object, *args: Any, **kwargs: Any) -> Any:
        if host is not None and not _is_loopback(host):
            raise NetworkBlockedError(f"tests must not touch the network (name lookup of {host!r})")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


@pytest.fixture(autouse=True)
def _hermetic_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (*SECRET_ENV_VARS, *PLAIN_ENV_VARS):
        monkeypatch.delenv(name, raising=False)
