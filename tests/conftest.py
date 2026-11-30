"""Shared pytest configuration. Kept minimal and generic: agent-specific fixtures live in their test files.

Two autouse safety nets apply to every test:
- No network: outbound TCP connections to non-loopback hosts raise `NetworkBlockedError`.
  Use `httpx.MockTransport` / respx and inject `sleep` / `clock` instead.
- Hermetic env: SkyWatch secret / config env vars from the developer's shell are removed, so
  `Secrets.from_env()` sees only what a test sets explicitly.
"""

from __future__ import annotations

import socket

import pytest

SKYWATCH_ENV_VARS = (
    "TRAVELPAYOUTS_TOKEN",
    "SERPAPI_KEY",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "RESEND_API_KEY",
    "RESEND_FROM",
    "ALERT_EMAIL_TO",
    "SMTP_HOST",
    "SMTP_PORT",
    "SMTP_USER",
    "SMTP_PASS",
    "SMTP_FROM",
    "SKYWATCH_DASHBOARD_URL",
)

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


class NetworkBlockedError(RuntimeError):
    """Raised when a test tries to open a real network connection."""


def _check(sock: socket.socket, address: object) -> None:
    if sock.family in (socket.AF_INET, socket.AF_INET6):
        host = address[0] if isinstance(address, tuple) else address
        if host not in _LOOPBACK:
            raise NetworkBlockedError(f"tests must not touch the network (connect to {address!r})")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def connect(self: socket.socket, address: object) -> None:
        _check(self, address)
        return real_connect(self, address)

    def connect_ex(self: socket.socket, address: object) -> int:
        _check(self, address)
        return real_connect_ex(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)


@pytest.fixture(autouse=True)
def _hermetic_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in SKYWATCH_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
