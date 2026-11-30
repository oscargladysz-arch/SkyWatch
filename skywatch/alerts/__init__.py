"""Deal alerting: candidate selection, dedup ledger, rendering and delivery (ARCHITECTURE.md §8).

``ChannelNotifier`` is the default ``engine.Notifier``: Telegram cards (+ digest) and one email
digest per run, configured purely from ``Secrets``. Missing secrets are logged and reported as
``not_configured``; delivery problems are reported as ``error``. It never raises.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

import httpx

from ..catalog import Catalog
from ..config import Secrets, Settings
from .email import EmailResult, SmtpFactory, send_email
from .ledger import AlertLedger, LedgerEntry, entries_for_deals, load_ledger, save_ledger
from .render import DealView, build_deal_view, render_email, telegram_messages
from .select import filter_new_deals, is_alert_candidate, select_candidates
from .telegram import TelegramResult, TelegramSender

if TYPE_CHECKING:
    from ..engine import ScoredRoute

log = logging.getLogger(__name__)

__all__ = [
    "AlertLedger",
    "ChannelNotifier",
    "DealView",
    "LedgerEntry",
    "build_deal_view",
    "build_notifier",
    "entries_for_deals",
    "filter_new_deals",
    "is_alert_candidate",
    "load_ledger",
    "save_ledger",
    "select_candidates",
]


class ChannelNotifier:
    """Default notifier: Telegram + email, built from ``Secrets``.

    ``dispatch(deals, context)`` returns ``{"telegram": status, "email": status}`` with statuses
    ``sent | skipped | not_configured | error``. ``context`` keys used: ``now`` (datetime),
    ``mode``, ``dashboard_url``, ``health`` (``TelemetryRecorder.interim()`` or None), ``coverage``
    and ``baseline_maturity_pct``; all are optional.
    """

    def __init__(
        self,
        settings: Settings,
        secrets: Secrets,
        catalog: Catalog,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        smtp_factory: SmtpFactory | None = None,
    ) -> None:
        self.settings = settings
        self.secrets = secrets
        self.catalog = catalog
        self._transport = transport
        self._sleep = sleep
        self._smtp_factory = smtp_factory
        self.last_results: dict[str, TelegramResult | EmailResult] = {}

    def _views(self, deals: Sequence[ScoredRoute], dashboard_url: str | None) -> list[DealView]:
        views: list[DealView] = []
        for deal in deals:
            try:
                views.append(build_deal_view(deal, self.catalog, dashboard_url))
            except (KeyError, ValueError):
                log.exception("alerts: cannot render %s; skipping it", getattr(deal, "key", "?"))
        return views

    def _telegram(self, views: Sequence[DealView], dashboard_url: str | None) -> str:
        if not self.secrets.has_telegram:
            log.info("alerts: Telegram not configured (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID missing)")
            return "not_configured"
        messages = telegram_messages(
            views, max_cards=self.settings.alerts.telegram_max_cards, dashboard_url=dashboard_url
        )
        sender = TelegramSender(
            self.secrets.telegram_bot_token or "",
            self.secrets.telegram_chat_id or "",
            transport=self._transport,
            sleep=self._sleep,
        )
        result = sender.send(messages)
        self.last_results["telegram"] = result
        log.info("alerts: Telegram %s (%d sent, %d failed)", result.status, result.sent, result.failed)
        return result.status

    def _email(self, views: Sequence[DealView], context: dict[str, Any]) -> str:
        if not self.secrets.has_email:
            log.info("alerts: email not configured (RESEND_API_KEY or SMTP_* + ALERT_EMAIL_TO missing)")
            return "not_configured"
        content = render_email(views, context, min_drop_pct=self.settings.alerts.min_drop_pct)
        result = send_email(
            content, self.secrets, transport=self._transport, sleep=self._sleep, smtp_factory=self._smtp_factory
        )
        self.last_results["email"] = result
        if result.status == "sent":
            log.info("alerts: email sent via %s", result.provider)
        else:
            log.warning("alerts: email %s (%s)", result.status, result.error)
        return result.status

    @staticmethod
    def _guarded(channel: str, send: Callable[..., str], *args: Any) -> str:
        try:
            return send(*args)
        except Exception:  # defensive: a channel must never take the run down
            log.exception("alerts: %s channel crashed", channel)
            return "error"

    def dispatch(self, deals: list[ScoredRoute], context: dict[str, Any]) -> dict[str, str]:
        dashboard_url = context.get("dashboard_url", self.settings.dashboard_url)
        views = self._views(deals, dashboard_url)
        if not views:
            return {"telegram": "skipped", "email": "skipped"}
        ctx = {**context, "dashboard_url": dashboard_url}
        return {
            "telegram": self._guarded("telegram", self._telegram, views, dashboard_url),
            "email": self._guarded("email", self._email, views, ctx),
        }


def build_notifier(
    settings: Settings,
    secrets: Secrets,
    catalog: Catalog,
    *,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
    smtp_factory: SmtpFactory | None = None,
) -> ChannelNotifier:
    """The default ``Notifier`` used by ``engine.process_run`` when none is injected."""
    return ChannelNotifier(settings, secrets, catalog, transport=transport, sleep=sleep, smtp_factory=smtp_factory)
