"""Deal alerts: candidates, the cooldown ledger, the texts and their delivery (ARCHITECTURE.md §8).

``ChannelNotifier`` is the default ``engine.Notifier``: Telegram cards with a digest, and one email digest per run,
configured from ``Secrets`` alone.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

import httpx

from ..catalog import Catalog
from ..config import Secrets, Settings
from ..models import ChannelStatus
from .email import SmtpFactory, send_email
from .render import DealView, build_deal_view, render_email, telegram_messages
from .telegram import TelegramSender

if TYPE_CHECKING:
    from ..engine import ScoredTrip

log = logging.getLogger(__name__)

__all__ = ["ChannelNotifier", "build_notifier"]


class ChannelNotifier:
    """The default notifier: Telegram and email, built from ``Secrets``.

    ``dispatch(deals, context)`` sends the new deals of one run and returns ``{"telegram": status, "email":
    status}``; it never raises. A channel without its secrets is ``not_configured`` (and logged), a channel without
    a deal it can render is ``skipped``, and a channel that delivered nothing is ``error``. The context is the one of
    §8: ``now``, ``run_day``, ``mode``, ``dashboard_url``, ``health`` (the recorder's interim view or None),
    ``coverage``, ``baseline_maturity_pct`` and ``candidates_total``. The texts use all of them except ``run_day``
    and ``candidates_total``. Without ``dashboard_url`` in the context the settings give it.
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

    def _views(self, deals: Sequence[ScoredTrip], dashboard_url: str | None) -> list[DealView]:
        views: list[DealView] = []
        for deal in deals:
            try:
                views.append(build_deal_view(deal, self.catalog, self.settings, dashboard_url))
            except Exception:  # a deal that cannot be rendered must not stop the others
                log.exception("alerts: cannot render %s; it is left out", deal.key)
        return views

    def _telegram(self, views: Sequence[DealView], dashboard_url: str | None) -> ChannelStatus:
        if not self.secrets.has_telegram:
            log.info("alerts: Telegram is not configured (TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is missing)")
            return "not_configured"
        if not views:
            return "skipped"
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
        log.info("alerts: Telegram %s (%d sent, %d failed)", result.status, result.sent, result.failed)
        return "sent" if result.status == "sent" else "error"

    def _email(self, views: Sequence[DealView], context: dict[str, Any]) -> ChannelStatus:
        if not self.secrets.has_email:
            log.info(
                "alerts: email is not configured (it needs ALERT_EMAIL_TO and either RESEND_API_KEY "
                "or SMTP_HOST, SMTP_USER and SMTP_PASS)"
            )
            return "not_configured"
        if not views:
            return "skipped"
        content = render_email(views, context, min_drop_pct=self.settings.alerts.min_drop_pct)
        result = send_email(
            content, self.secrets, transport=self._transport, sleep=self._sleep, smtp_factory=self._smtp_factory
        )
        if result.status == "sent":
            log.info("alerts: email sent via %s", result.provider)
            return "sent"
        log.warning("alerts: email %s (%s)", result.status, result.error)
        return "not_configured" if result.status == "not_configured" else "error"

    @staticmethod
    def _guarded(channel: str, send: Callable[..., ChannelStatus], *args: Any) -> ChannelStatus:
        try:
            return send(*args)
        except Exception:  # a channel must never take the run down
            log.exception("alerts: the %s channel crashed", channel)
            return "error"

    def dispatch(self, deals: list[ScoredTrip], context: dict[str, Any]) -> dict[str, ChannelStatus]:
        dashboard_url = context.get("dashboard_url", self.settings.dashboard_url)
        views = self._views(deals, dashboard_url)
        return {
            "telegram": self._guarded("telegram", self._telegram, views, dashboard_url),
            "email": self._guarded("email", self._email, views, {**context, "dashboard_url": dashboard_url}),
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
    """The notifier that ``engine.process_run`` uses when none is injected."""
    return ChannelNotifier(settings, secrets, catalog, transport=transport, sleep=sleep, smtp_factory=smtp_factory)
