"""The offers of every trip, the only reader and writer of state/offers.json (ARCHITECTURE.md §5.5, §6.2).

The store keeps one record per trip: the query it belongs to, when the trip was asked for last and when it got its
last answer, and the best offers of that answer. A new answer replaces the old one completely. Ingestion writes
the store; the plan, the engine and the freshness counters read it::

    {"mode": "live", "schema_version": 2, "updated_at": "...",
     "trips": {"REK:long_weekend": {"query": "3f2a9c01b7de", "tried": "2026-12-22T02:17:05Z",
                                    "checked": "2026-12-22T02:17:05Z", "offers": [
         {"usd": 460, "bags": [1, 0, 0], "link": "https://kiwi.com/u/9jyp445c7d",
          "out": {"from": "JFK", "to": "KEF", "dep": "2027-04-08T23:10", "arr": "2027-04-09T08:55",
                  "min": 345, "stops": [], "by": ["Icelandair"]},
          "back": {...}}]}}}

A file that breaks the format is refused with StateFileError, which names the trip.
"""

from __future__ import annotations

import re
import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..models import Bags, BundleMode, Flight, Offer, split_trip_key
from ..scoring import round_half_up
from ..timeutil import hours_between, parse_iso
from ..trips import active_slots, parse_slot_id
from .statefile import StateFileError, load_state_doc, save_state_doc

if TYPE_CHECKING:
    from ..trips import Trip, TripContext

#: The offers kept per trip: the current fare and four other departure days.
MAX_OFFERS = 5

_RECORD_KEYS = frozenset({"query", "tried", "checked", "offers"})
_OFFER_KEYS = frozenset({"usd", "bags", "link", "out", "back"})
_FLIGHT_KEYS = frozenset({"from", "to", "dep", "arr", "min", "stops", "by"})
_QUERY = re.compile(r"[0-9a-f]{12}")
_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


@dataclass(frozen=True, slots=True)
class TripRecord:
    """What is known about one trip. The times are the starts of runs."""

    query: str  # Trip.query the record belongs to
    tried_at: str  # the newest run that asked for the trip and got through with it, answered or not
    checked_at: str | None  # the newest run that got an answer
    offers: tuple[Offer, ...]  # what fitted in that answer: cheapest first, each with another departure day

    @property
    def failed(self) -> bool:
        """The newest attempt got no answer."""
        return self.checked_at != self.tried_at


class OfferStore:
    """One TripRecord per trip that was asked for at least once."""

    def __init__(self) -> None:
        self._records: dict[str, TripRecord] = {}

    @classmethod
    def from_doc(cls, doc: Mapping[str, Any] | None) -> OfferStore:
        """The store of a document as load_state_doc returns it. StateFileError for a record that breaks the format."""
        store = cls()
        trips = (doc or {}).get("trips", {})
        if not isinstance(trips, Mapping):
            raise StateFileError("'trips' must be an object")
        for key, raw in trips.items():
            try:
                parse_slot_id(split_trip_key(key)[1])
                store._records[key] = _read_record(raw)
            except ValueError as exc:
                raise StateFileError(f"trips.{key}: {exc}") from exc
        return store

    def to_doc(self) -> dict[str, Any]:
        """The payload of the file, without the state envelope."""
        return {"trips": {key: _record_doc(record) for key, record in sorted(self._records.items())}}

    def trip_keys(self) -> list[str]:
        return sorted(self._records)

    def record(self, trip: Trip) -> TripRecord | None:
        """The record of the trip; None without one and for a record of another query."""
        record = self._records.get(trip.key)
        return record if record is not None and record.query == trip.query else None

    def put_answer(self, trip: Trip, offers: Iterable[Offer], at: str) -> None:
        """Store what a complete answer holds: the cheapest offer of each departure day, at most MAX_OFFERS."""
        best: dict[str, Offer] = {}
        for offer in sorted(offers, key=Offer.sort_key):
            best.setdefault(offer.depart_date, offer)
        self._records[trip.key] = TripRecord(trip.query, _timestamp(at), at, tuple(best.values())[:MAX_OFFERS])

    def put_failure(self, trip: Trip, at: str) -> None:
        """Remember an attempt that got no answer; what earlier runs found stays."""
        old = self.record(trip)
        checked, offers = (None, ()) if old is None else (old.checked_at, old.offers)
        tried = max(_timestamp(at), checked or at)  # a run with an earlier clock must not write a file no run can read
        self._records[trip.key] = TripRecord(trip.query, tried, checked, offers)

    def prune(self, universe: Sequence[Trip]) -> set[str]:
        """Drop the trips that are not in the universe and the records of another query; the keys of the latter."""
        queries = {trip.key: trip.query for trip in universe}
        restarted = {key for key, record in self._records.items() if queries.get(key, record.query) != record.query}
        self._records = {
            key: record for key, record in self._records.items() if key in queries and key not in restarted
        }
        return restarted


def load_offers(path: Path | str, *, mode: BundleMode) -> OfferStore:
    """The store in ``path``, empty when the file is missing. Raises StateModeError and StateFileError."""
    doc = load_state_doc(path, mode=mode)
    try:
        return OfferStore.from_doc(doc)
    except StateFileError as exc:
        raise StateFileError(f"{Path(path)}: {exc}") from exc


def save_offers(path: Path | str, store: OfferStore, *, mode: BundleMode, now: datetime) -> bool:
    """Write the store, one trip per line. True when the file changed; raises StateModeError."""
    return save_state_doc(path, store.to_doc(), mode=mode, now=now, expand_keys=("trips",))


# ---- what the readers ask ------------------------------------------------------------------------


def age_hours(record: TripRecord, now: datetime) -> float | None:
    """Hours since the last answer; None without one."""
    return None if record.checked_at is None else hours_between(parse_iso(record.checked_at), now)


def is_usable(record: TripRecord | None, *, now: datetime, ttl_hours: int) -> bool:
    """The trip was answered at most ``ttl_hours`` ago."""
    age = None if record is None else age_hours(record, now)
    return age is not None and age <= ttl_hours


def current_offers(
    record: TripRecord | None, *, ctx: TripContext, now: datetime, ttl_hours: int
) -> tuple[Offer, ...]:
    """The offers that count today, cheapest first: of a usable record, with a departure from ctx.first_depart on."""
    if record is None or not is_usable(record, now=now, ttl_hours=ttl_hours):
        return ()
    first = ctx.first_depart.isoformat()
    return tuple(offer for offer in record.offers if offer.depart_date >= first)


def freshness(
    store: OfferStore, universe: Sequence[Trip], *, ctx: TripContext, now: datetime, ttl_hours: int
) -> dict[str, Any]:
    """The Freshness block of the telemetry document (§9.3): the counters over all trips and per active slot."""

    def counts(trips: Sequence[Trip]) -> dict[str, Any]:
        records = [store.record(trip) for trip in trips]
        ages = [age for record in records if record is not None and (age := age_hours(record, now)) is not None]
        priced = [
            age_hours(record, now)
            for record in records
            if record is not None and current_offers(record, ctx=ctx, now=now, ttl_hours=ttl_hours)
        ]
        return {
            "trips_total": len(trips),
            "trips_with_price": len(priced),
            "checked_1d": sum(age <= 24 for age in ages),
            "checked_3d": sum(age <= 72 for age in ages),
            "checked_7d": sum(age <= 168 for age in ages),
            "never_checked": sum(record is None for record in records),
            "last_try_failed": sum(record is not None and record.failed for record in records),
            "median_age_hours": round_half_up(statistics.median(priced)) if priced else None,
        }

    by_slot: dict[str, list[Trip]] = {slot.id: [] for slot in active_slots(ctx)}  # a slot can be without a trip
    for trip in universe:
        by_slot.setdefault(trip.slot.id, []).append(trip)
    return {**counts(universe), "by_slot": {slot: counts(trips) for slot, trips in by_slot.items()}}


# ---- the file ------------------------------------------------------------------------------------


def _timestamp(value: Any) -> str:
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
        raise ValueError(f"not a timestamp: {value!r}")
    parse_iso(value)
    return value


def _object(value: Any, keys: frozenset[str], what: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or value.keys() != keys:
        raise ValueError(f"{what} needs exactly the keys {', '.join(sorted(keys))}")
    return value


def _texts(value: Any, what: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError(f"{what} must be a list")
    return tuple(value)


def _read_record(raw: Any) -> TripRecord:
    raw = _object(raw, _RECORD_KEYS, "a trip")
    if not isinstance(raw["query"], str) or not _QUERY.fullmatch(raw["query"]):
        raise ValueError(f"not a query: {raw['query']!r}")
    tried = _timestamp(raw["tried"])
    checked = None if raw["checked"] is None else _timestamp(raw["checked"])
    if checked is not None and checked > tried:
        raise ValueError(f"checked {checked} is after tried {tried}")
    if not isinstance(raw["offers"], list) or len(raw["offers"]) > MAX_OFFERS:
        raise ValueError(f"offers must be a list of at most {MAX_OFFERS}")
    offers = tuple(_read_offer(item) for item in raw["offers"])
    if offers and checked is None:
        raise ValueError("offers without an answer")
    if list(offers) != sorted(offers, key=Offer.sort_key):
        raise ValueError("offers must be sorted, the cheapest first")
    if len({offer.depart_date for offer in offers}) != len(offers):
        raise ValueError("two offers have the same departure day")
    return TripRecord(raw["query"], tried, checked, offers)


def _read_offer(raw: Any) -> Offer:
    raw = _object(raw, _OFFER_KEYS, "an offer")
    bags = raw["bags"]
    if bags is not None and (not isinstance(bags, list) or len(bags) != 3):
        raise ValueError("bags must be null or three counts")
    return Offer(
        price_usd=raw["usd"],
        outbound=_read_flight(raw["out"]),
        inbound=_read_flight(raw["back"]),
        bags=None if bags is None else Bags(*bags),
        link=raw["link"],
    )


def _read_flight(raw: Any) -> Flight:
    raw = _object(raw, _FLIGHT_KEYS, "a flight")
    return Flight(
        origin=raw["from"],
        dest=raw["to"],
        departs=raw["dep"],
        arrives=raw["arr"],
        minutes=raw["min"],
        stops=_texts(raw["stops"], "stops"),
        airlines=_texts(raw["by"], "by"),
    )


def _record_doc(record: TripRecord) -> dict[str, Any]:
    return {
        "query": record.query,
        "tried": record.tried_at,
        "checked": record.checked_at,
        "offers": [_offer_doc(offer) for offer in record.offers],
    }


def _offer_doc(offer: Offer) -> dict[str, Any]:
    bags = offer.bags
    return {
        "usd": offer.price_usd,
        "out": _flight_doc(offer.outbound),
        "back": _flight_doc(offer.inbound),
        "bags": None if bags is None else [bags.personal_item, bags.cabin_bag, bags.checked_bag],
        "link": offer.link,
    }


def _flight_doc(flight: Flight) -> dict[str, Any]:
    return {
        "from": flight.origin,
        "to": flight.dest,
        "dep": flight.departs,
        "arr": flight.arrives,
        "min": flight.minutes,
        "stops": list(flight.stops),
        "by": list(flight.airlines),
    }
