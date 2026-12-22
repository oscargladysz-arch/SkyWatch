"""Alert candidates and the new deals of a run (ARCHITECTURE.md §8).

A candidate is a VERIFIED trip whose fare was found in this run and is at least ``alerts.min_drop_pct`` below the
trip's usual price. All three trip types alert. The candidates that the cooldown ledger lets through are the new
deals of the run.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING

from ..config import AlertSettings, Settings
from .ledger import AlertLedger

if TYPE_CHECKING:
    from ..engine import ScoredTrip


def _candidate_order(trip: ScoredTrip, settings: Settings) -> tuple[float, int, str] | None:
    """The sort key ``(-drop_pct, price_usd, trip key)`` of a candidate, None for any other trip."""
    fare, drop = trip.fare, trip.drop_pct
    if trip.status != "VERIFIED" or fare is None or not trip.fresh or drop is None:
        return None
    if drop < float(settings.alerts.min_drop_pct):
        return None
    return (-drop, fare.price_usd, trip.key)


def is_alert_candidate(trip: ScoredTrip, settings: Settings) -> bool:
    """True when ``trip`` qualifies for an alert in this run, before the cooldown ledger."""
    return _candidate_order(trip, settings) is not None


def select_candidates(trips: Iterable[ScoredTrip], settings: Settings) -> list[ScoredTrip]:
    """Every candidate: the biggest drop first, then the lower price, then the trip key."""
    keyed: list[tuple[tuple[float, int, str], ScoredTrip]] = []
    for trip in trips:
        order = _candidate_order(trip, settings)
        if order is not None:
            keyed.append((order, trip))
    keyed.sort(key=lambda item: item[0])
    return [trip for _, trip in keyed]


def filter_new_deals(
    candidates: Iterable[ScoredTrip], ledger: AlertLedger, alerts: AlertSettings, *, now: datetime
) -> list[ScoredTrip]:
    """The candidates that the cooldown ledger lets through, in their order."""
    new: list[ScoredTrip] = []
    for trip in candidates:
        fare = trip.fare
        if fare is not None and ledger.should_alert(
            trip.key,
            depart_date=fare.depart_date,
            return_date=fare.return_date,
            price_usd=fare.price_usd,
            now=now,
            alerts=alerts,
        ):
            new.append(trip)
    return new
