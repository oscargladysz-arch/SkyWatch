"""Telegram Bot API delivery: ``sendMessage`` with ``parse_mode=HTML`` (ARCHITECTURE.md §8).

Flood-limit safe: messages are spaced ``MESSAGE_SPACING_S`` apart through an injectable ``sleep``,
HTTP 429 honours ``parameters.retry_after`` (or the ``Retry-After`` header), 5xx / network errors
are retried with a short backoff, and auth errors (401/403/404) stop the batch. The bot token,
which is part of the request URL, and the chat id are never logged and never included in error strings.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

log = logging.getLogger(__name__)

TELEGRAM_API_BASE = "https://api.telegram.org"
MESSAGE_SPACING_S = 1.1  # Telegram allows ~1 message/second per chat
MAX_ATTEMPTS = 3
MAX_RETRY_AFTER_S = 60.0  # longer flood waits abort the batch instead of stalling CI
BACKOFF_S = (1.0, 2.0, 4.0)
USER_AGENT = "SkyWatch/1.0 (+flight-deal monitor)"


@dataclass(frozen=True, slots=True)
class TelegramResult:
    status: str  # "sent" (>= 1 message delivered) | "error"
    sent: int
    failed: int
    error: str | None = None


def _json_body(resp: httpx.Response) -> dict[str, Any]:
    try:
        body = resp.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _retry_after_seconds(resp: httpx.Response, body: dict[str, Any]) -> float:
    params = body.get("parameters")
    if isinstance(params, dict) and isinstance(params.get("retry_after"), int | float):
        return max(0.0, float(params["retry_after"]))
    header = resp.headers.get("Retry-After")
    try:
        return max(0.0, float(header)) if header is not None else 1.0
    except ValueError:
        return 1.0


class TelegramSender:
    """Sends a batch of HTML messages to one chat."""

    def __init__(
        self,
        token: str,
        chat_id: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        timeout: float = 20.0,
        base_url: str = TELEGRAM_API_BASE,
    ) -> None:
        self._token = token
        self._chat_id = chat_id
        self._transport = transport
        self._sleep = sleep
        self._timeout = timeout
        self._url = f"{base_url.rstrip('/')}/bot{token}/sendMessage"

    def _redact(self, text: str) -> str:
        for secret in filter(None, (self._token, self._chat_id)):
            text = text.replace(secret, "***")
        return text

    def _send_one(self, client: httpx.Client, text: str) -> tuple[bool, bool, str | None]:
        """Returns ``(delivered, fatal, error)``; ``fatal`` stops the rest of the batch."""
        payload = {
            "chat_id": self._chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        error: str | None = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            last = attempt == MAX_ATTEMPTS
            try:
                resp = client.post(self._url, json=payload)
            except httpx.HTTPError as exc:
                error = f"network error ({type(exc).__name__})"
                if last:
                    return False, False, error
                self._sleep(BACKOFF_S[attempt - 1])
                continue
            body = _json_body(resp)
            if resp.status_code == 200 and body.get("ok") is True:
                return True, False, None
            description = self._redact(str(body.get("description") or resp.reason_phrase or "error"))
            if resp.status_code == 429:
                wait = _retry_after_seconds(resp, body)
                error = f"HTTP 429 rate limited (retry_after={wait:g}s)"
                if last or wait > MAX_RETRY_AFTER_S:
                    return False, True, error
                self._sleep(wait)
                continue
            if resp.status_code >= 500:
                error = f"HTTP {resp.status_code}: {description}"
                if last:
                    return False, False, error
                self._sleep(BACKOFF_S[attempt - 1])
                continue
            return False, resp.status_code in (401, 403, 404), f"HTTP {resp.status_code}: {description}"
        return False, False, error

    def send(self, messages: Sequence[str]) -> TelegramResult:
        """Send messages in order, ``MESSAGE_SPACING_S`` apart."""
        sent = failed = 0
        error: str | None = None
        with httpx.Client(
            transport=self._transport, timeout=self._timeout, headers={"User-Agent": USER_AGENT}
        ) as client:
            for i, text in enumerate(messages):
                if i:
                    self._sleep(MESSAGE_SPACING_S)
                ok, fatal, err = self._send_one(client, text)
                if ok:
                    sent += 1
                    continue
                failed += 1
                error = err
                log.warning("telegram: message %d/%d failed: %s", i + 1, len(messages), err)
                if fatal:
                    failed += len(messages) - i - 1
                    break
        if sent and failed:
            log.warning("telegram: partial delivery (%d sent, %d failed)", sent, failed)
        return TelegramResult(status="sent" if sent else "error", sent=sent, failed=failed, error=error)
