"""Alert candidate selection and dedup filtering (ARCHITECTURE.md §8).

A candidate is a route that is ``VERIFIED`` (warming-up routes never alert), whose primary fare
was fetched **fresh this run**, is a valid round trip in the strict window (3-5 nights by default;
flex only when ``alerts.include_flex``) and is at least ``alerts.min_drop_pct`` below its median.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING

from ..config import AlertSettings, Settings
from .ledger import AlertLedger

if TYPE_CHECKING:
    from ..engine import ScoredRoute


def _nights_in_window(settings: Settings, window: str, nights: int) -> bool:
    search = settings.search
    if window == "strict":
        return search.nights_min <= nights <= search.nights_max
    if window == "flex":
        return search.flex.enabled and search.flex.nights_min <= nights <= search.flex.nights_max
    return False


def is_alert_candidate(route: ScoredRoute, settings: Settings) -> bool:
    """True when ``route`` qualifies for an alert this run (before ledger dedup)."""
    alerts = settings.alerts
    fare = route.fare
    if route.status != "VERIFIED" or fare is None or route.drop_pct is None:
        return False
    if not route.fresh:
        return False
    if fare.window == "flex" and not alerts.include_flex:
        return False
    if not fare.return_date or not _nights_in_window(settings, fare.window, fare.nights):
        return False
    return route.drop_pct >= float(alerts.min_drop_pct)


def select_candidates(routes: Iterable[ScoredRoute], settings: Settings) -> list[ScoredRoute]:
    """All candidates, biggest drop first (then cheaper, then route key for determinism)."""
    picked = [r for r in routes if is_alert_candidate(r, settings)]
    picked.sort(key=lambda r: (-(r.drop_pct or 0.0), r.fare.price_usd if r.fare else 0, r.key))
    return picked


def filter_new_deals(
    candidates: Iterable[ScoredRoute], ledger: AlertLedger, alerts: AlertSettings, *, now: datetime
) -> list[ScoredRoute]:
    """Candidates that are not suppressed by the cooldown ledger (order preserved)."""
    out: list[ScoredRoute] = []
    for r in candidates:
        if r.fare is None:
            continue
        if ledger.should_alert(
            r.key,
            depart_date=r.fare.depart_date,
            return_date=r.fare.return_date,
            price_usd=r.fare.price_usd,
            now=now,
            alerts=alerts,
        ):
            out.append(r)
    return out
