"""Shared Literals, keys and records (ARCHITECTURE.md §1).

Imports nothing from skywatch at runtime: every other module may import this one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .history.offers import OfferStore

OriginCode = str  # one of settings.origins: EWR JFK PHL IAD BWI DCA
TripType = Literal["long_weekend", "break_8", "break_11"]
TRIP_TYPES: tuple[TripType, ...] = ("long_weekend", "break_8", "break_11")  # fixed display order
FareSource = Literal["kiwi", "demo", "mock"]
TripStatus = Literal["VERIFIED", "WARMING_UP", "NO_DATA"]
NoDataReason = Literal["no_itinerary", "lookup_failed", "stale", "not_checked"]
DealTier = Literal["STEAL", "GREAT_DEAL", "GOOD_DEAL", "TYPICAL", "ABOVE_AVG", "OVERPRICED"]
NationCoverage = Literal["LIVE", "WARMING_UP", "NO_DATA"]
HealthStatus = Literal["HEALTHY", "DEGRADED", "ERROR"]
ProviderStatus = Literal["ok", "blocked", "error", "disabled"]
StopReason = Literal[
    "all_checked",
    "time_budget",
    "request_budget",
    "error_streak",
    "http_block",
    "redirect",
    "bot_check",
    "disabled",
]
Outcome = Literal["found", "empty", "invalid", "error"]
HardStop = Literal["http_block", "redirect", "bot_check"]
ChannelStatus = Literal["sent", "skipped", "not_configured", "error", "disabled"]
RunMode = Literal["live", "dry_run", "mock", "demo"]
BundleMode = Literal["live", "mock", "demo"]  # `mode` of state files and bundles
FARE_SOURCE_BY_MODE: dict[BundleMode, FareSource] = {"live": "kiwi", "mock": "mock", "demo": "demo"}

_AIRPORT = re.compile(r"[A-Z0-9]{3}")
_STOP = re.compile(r"[A-Z0-9]{3}(/[A-Z0-9]{3})?")
_LOCAL_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}")
_BOOKING_LINK = re.compile(r"https://(www\.)?kiwi\.com/[!-~]+")
_SURROGATE = re.compile(r"[\ud800-\udfff]")


def trip_key(city: str, slot_id: str) -> str:
    """'REK:long_weekend' (city code upper-cased, then the slot id)."""
    return f"{city.upper()}:{slot_id}"


def split_trip_key(key: str) -> tuple[str, str]:
    """(city, slot_id), split at the first ':'; ValueError without one."""
    city, sep, slot = key.partition(":")
    if not sep:
        raise ValueError(f"not a trip key: {key!r}")
    return city, slot


# ---- offers --------------------------------------------------------------------------------------
# The records check themselves, so an answer and a state file are held to the same rules: whoever builds one
# from foreign data catches ValueError.


def _count(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def _local_time(value: object) -> bool:
    if not isinstance(value, str) or not _LOCAL_TIME.fullmatch(value):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _name(value: object) -> bool:
    """A text that is not blank and that a file can hold: a JSON escape can stand for half a character (a lone
    surrogate), which UTF-8 cannot encode."""
    return isinstance(value, str) and bool(value.strip()) and not _SURROGATE.search(value)


def is_booking_link(value: object) -> bool:
    """A page of Kiwi.com; any other link in an answer or a state file is not a booking link."""
    return isinstance(value, str) and _BOOKING_LINK.fullmatch(value) is not None


@dataclass(frozen=True, slots=True)
class Flight:
    """One direction of an offer, from the first take-off to the last landing. Times are local to the airport."""

    origin: str  # airport code of the first take-off
    dest: str  # airport code of the last landing
    departs: str  # YYYY-MM-DDTHH:MM
    arrives: str
    minutes: int  # layovers included
    stops: tuple[str, ...]  # where you change planes, in order; () = nonstop; 'LGW/LHR' = you change airports there
    airlines: tuple[str, ...]  # airline names, each once, in the order they are flown; () = not stated

    def __post_init__(self) -> None:
        for code in (self.origin, self.dest):
            if not isinstance(code, str) or not _AIRPORT.fullmatch(code):
                raise ValueError(f"not an airport code: {code!r}")
        for time in (self.departs, self.arrives):
            if not _local_time(time):
                raise ValueError(f"not a local time: {time!r}")
        if not _count(self.minutes, 1):
            raise ValueError(f"not a travel time in minutes: {self.minutes!r}")
        for stop in self.stops:
            if not isinstance(stop, str) or not _STOP.fullmatch(stop):
                raise ValueError(f"not a stop: {stop!r}")
        for name in self.airlines:
            if not _name(name):
                raise ValueError(f"not an airline name: {name!r}")
        if len(set(self.airlines)) != len(self.airlines):
            raise ValueError(f"an airline is named twice: {self.airlines!r}")


@dataclass(frozen=True, slots=True)
class Bags:
    """What the price includes, as counts."""

    personal_item: int
    cabin_bag: int
    checked_bag: int

    def __post_init__(self) -> None:
        for count in (self.personal_item, self.cabin_bag, self.checked_bag):
            if not _count(count, 0):
                raise ValueError(f"not a number of bags: {count!r}")


@dataclass(frozen=True, slots=True)
class Offer:
    """One round trip with its price: one adult, economy, base fare. Its dates run from home to home."""

    price_usd: int
    outbound: Flight
    inbound: Flight
    bags: Bags | None  # None: the source does not say
    link: str | None  # the booking page at Kiwi.com

    def __post_init__(self) -> None:
        if not _count(self.price_usd, 1):
            raise ValueError(f"not a price in whole USD: {self.price_usd!r}")
        if self.link is not None and not is_booking_link(self.link):
            raise ValueError(f"not a booking link: {self.link!r}")
        if self.return_date < self.depart_date:
            raise ValueError(f"back on {self.return_date}, before leaving on {self.depart_date}")

    @property
    def depart_date(self) -> str:
        """YYYY-MM-DD, the day of the first take-off at home."""
        return self.outbound.departs[:10]

    @property
    def return_date(self) -> str:
        """YYYY-MM-DD, the day of the last landing at home."""
        return self.inbound.arrives[:10]

    @property
    def days(self) -> int:
        """The days from home to home, both included."""
        return (date.fromisoformat(self.return_date) - date.fromisoformat(self.depart_date)).days + 1

    @property
    def origin(self) -> str:
        """The home airport the trip starts from."""
        return self.outbound.origin

    @property
    def stops(self) -> int:
        """The larger number of stops of the two directions."""
        return max(len(self.outbound.stops), len(self.inbound.stops))

    def sort_key(self) -> tuple[int, int, str, str]:
        """Cheapest first, then less time in the air and in airports, then the earlier dates."""
        minutes = self.outbound.minutes + self.inbound.minutes
        return (self.price_usd, minutes, self.outbound.departs, self.inbound.arrives)


@dataclass(frozen=True, slots=True)
class Fare:
    """The current fare of one trip (§7.2)."""

    city: str
    trip: TripType
    slot: str  # slot id
    break_id: str | None
    offer: Offer
    source: FareSource
    observed_at: str  # start of the run that got the answer
    google_flights_link: str

    @property
    def key(self) -> str:
        return trip_key(self.city, self.slot)

    @property
    def price_usd(self) -> int:
        return self.offer.price_usd

    @property
    def depart_date(self) -> str:
        return self.offer.depart_date

    @property
    def return_date(self) -> str:
        return self.offer.return_date

    @property
    def days(self) -> int:
        return self.offer.days


# ---- one run of the source -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LookupRecord:
    """One request to the source (§5.6)."""

    seq: int  # 1-based request number in the run
    provider: str  # "kiwi"
    trip: str | None  # trip key; None for the two requests that open the session
    search: str  # what it asked for, in words for the log; "" when trip is None
    follow_up: bool  # a further search after answers that were not enough (§5.4)
    outcome: Outcome | None  # None for a request without a trip and for one that ended on a hard stop
    signal: HardStop | None
    http_status: int | None  # None: no response
    latency_ms: int
    results: int  # itineraries in the answer
    fitting: int  # of those, the ones that fit the trip
    cheapest: int | None  # price of the cheapest that fits
    error: str | None  # at most 200 characters, never a URL with a query, never a body


@dataclass(slots=True)
class IngestResult:
    """Output of run_ingestion (§5.7)."""

    offers: OfferStore | None  # None when ingestion failed before it had a store
    checked: frozenset[str]  # keys of the trips that got their answer in this run
    lookups: list[LookupRecord]
    provider: str  # "kiwi"
    provider_status: ProviderStatus
    stop_reason: StopReason | None  # None when an exception ended the loop or ingestion
    requests: int  # requests sent, the two that open the session included
    trips_priced: int  # checked trips with at least one offer
    loop_seconds: float  # first request to last answer

    @classmethod
    def failed(cls, provider: str = "kiwi") -> IngestResult:
        """No store, nothing checked, provider status "error" and no stop reason."""
        return cls(
            offers=None,
            checked=frozenset(),
            lookups=[],
            provider=provider,
            provider_status="error",
            stop_reason=None,
            requests=0,
            trips_priced=0,
            loop_seconds=0.0,
        )
