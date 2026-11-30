"""Shared data contracts between ingestion (Agent 1), engine (Agent 2) and CLI/demo (Agent 4).

FROZEN by ARCHITECTURE.md §13. Extend only by adding optional fields with defaults.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any, Literal

OriginCode = str  # one of settings.origins: EWR JFK PHL IAD BWI DCA
FareSource = Literal["travelpayouts_dates", "travelpayouts_latest", "serpapi_explore", "demo", "mock"]
TripWindow = Literal["strict", "flex"]
RouteStatus = Literal["VERIFIED", "WARMING_UP", "NO_DATA"]
DealTier = Literal["STEAL", "GREAT_DEAL", "GOOD_DEAL", "TYPICAL", "ABOVE_AVG", "OVERPRICED"]
NationCoverage = Literal["LIVE", "WARMING_UP", "NO_DATA"]
HealthStatus = Literal["HEALTHY", "DEGRADED", "ERROR"]
ProviderStatus = Literal["ok", "degraded", "error", "not_configured", "quota_exhausted", "disabled", "skipped"]
RouteCheck = Literal["found", "empty", "error"]
RunMode = Literal["live", "dry_run", "mock", "demo"]
BundleMode = Literal["live", "mock", "demo"]  # value of `mode` in exported bundles / state files

FARE_SOURCES: tuple[str, ...] = ("travelpayouts_dates", "travelpayouts_latest", "serpapi_explore", "demo", "mock")
# Tie-break preference when two fares have the same price (lower index wins).
SOURCE_PRIORITY: dict[str, int] = {s: i for i, s in enumerate(FARE_SOURCES)}


def route_key(origin: str, city: str) -> str:
    """'JFK-BCN' (origin airport IATA + catalog city code)."""
    return f"{origin.upper()}-{city.upper()}"


def split_route_key(key: str) -> tuple[str, str]:
    origin, city = key.split("-", 1)
    return origin, city


@dataclass(frozen=True, slots=True)
class Fare:
    """One normalized, qualifying round-trip economy fare (ARCHITECTURE.md §5.5)."""

    origin: str  # monitored origin airport (EWR/JFK/PHL/IAD/BWI/DCA)
    city: str  # catalog city code (destination), e.g. 'BCN', 'TYO'
    price_usd: int  # total round-trip price, USD, rounded to int
    depart_date: str  # YYYY-MM-DD
    return_date: str  # YYYY-MM-DD
    nights: int  # (return_date - depart_date).days
    window: TripWindow  # 'strict' (3-5 nights) or 'flex' (6-7 nights)
    source: FareSource
    observed_at: str  # ISO UTC: when SkyWatch fetched it (run start time)
    google_flights_link: str
    dest_airport: str | None = None  # actual arrival airport if known (e.g. 'NRT')
    airline: str | None = None  # IATA airline code of the marketing carrier, if known
    stops: int | None = None  # max(outbound, return) transfers; None if unknown
    duration_minutes: int | None = None
    found_at: str | None = None  # ISO UTC: when the provider found/cached the price
    aviasales_link: str | None = None
    weekday_match: bool = False  # departs a preferred weekday AND returns a preferred weekday

    @property
    def key(self) -> str:
        return route_key(self.origin, self.city)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Fare:
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in names})

    def sort_key(self) -> tuple[int, int, str, str]:
        """Cheapest first; ties broken by source priority then dates (deterministic)."""
        return (self.price_usd, SOURCE_PRIORITY.get(self.source, 99), self.depart_date, self.return_date)


@dataclass(slots=True)
class IngestResult:
    """Output of skywatch.ingest.pipeline.run_ingestion (ARCHITECTURE.md §13)."""

    fares: list[Fare] = field(default_factory=list)  # deduped: cheapest per (route, depart, return)
    route_checks: dict[str, RouteCheck] = field(default_factory=dict)  # routes explicitly queried this run
    provider_status: dict[str, ProviderStatus] = field(default_factory=dict)  # travelpayouts / serpapi
    stats: dict[str, int] = field(default_factory=dict)  # rows_received, rows_kept, rejected_<reason>, ...
