"""In-process fake Travelpayouts + SerpApi for ``--mock-api`` and tests (ARCHITECTURE.md §5.2, §11).

``mock_transport(...)`` returns an ``httpx.MockTransport`` that serves the three provider payload
shapes of §5.2 so the *entire live code path* (ingest -> engine -> telemetry -> export) runs
offline. Nothing here opens a socket.

Endpoints emulated:
* ``GET {tp}/aviasales/v3/prices_for_dates``: bulk (no ``destination``; paginated by
  ``limit``/``page``, cheapest first) and gap-fill (``destination`` = city or airport code).
* ``GET {tp}/aviasales/v3/get_latest_prices``: bulk cached prices (paginated).
* ``GET {serpapi}/search.json?engine=google_travel_explore``: explore destinations.
Travelpayouts requires the ``X-Access-Token`` header (or ``token`` param), SerpApi an ``api_key``;
missing credentials get a 401 like the real services.

The fake fare universe (``MockWorld``) is deterministic per ``(seed, UTC day)``:
* Prices come from ``skywatch.demo.pricing`` and move at most ~±6.5 % day to day, so no route
  naturally drops >= 20 %. ``price_overrides`` (route key -> multiplier) injects deals.
* Coverage is realistic: some nations have no service at all (NO_DATA), remote islands are
  sparse and often flex-only, only ~70 % of routes appear in the bulk sweeps (the rest are found by
  gap-fill), and rows that the filters must reject are mixed in (10-night stays, LGA departures,
  business class, rows without ``origin_airport`` that rely on metro attribution).
"""

from __future__ import annotations

import asyncio
import itertools
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from functools import cached_property
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx

from ..catalog import Catalog
from ..config import Settings
from ..models import route_key
from ..timeutil import ensure_utc, iso_utc
from .pricing import (
    PACIFIC_MICROSTATES,
    REMOTE_ISLANDS,
    base_fare,
    next_weekday,
    one_way_minutes,
    pick_carrier,
    route_distance_km,
    signed,
    typical_stops,
    unit,
)

MOCK_TP_TOKEN = "mock-travelpayouts-token"
MOCK_SERPAPI_KEY = "mock-serpapi-key"
DEFAULT_MOCK_SEED = 7

#: Nations without any service in the mock world (exercises NO_DATA end to end).
MOCK_NO_SERVICE: frozenset[str] = frozenset({"KP", "YE", "SY"})

_US_EAST = "America/New_York"


class VirtualClock:
    """Monotonic virtual time. ``sleep`` advances it instantly, so rate limiting and backoff never
    really wait. Pass ``clock=vc`` and ``sleep=vc.sleep`` to ``run_ingestion``."""

    def __init__(self, start: float = 1_000.0) -> None:
        self._start = float(start)
        self._t = float(start)

    def __call__(self) -> float:
        return self._t

    @property
    def elapsed(self) -> float:
        return self._t - self._start

    def advance(self, seconds: float) -> None:
        if seconds > 0:
            self._t += float(seconds)

    async def sleep(self, seconds: float) -> None:
        self.advance(seconds)
        await asyncio.sleep(0)


@dataclass(frozen=True, slots=True)
class MockOffer:
    """One fake round-trip itinerary for a route on a given day."""

    origin: str
    city: str
    dest_airport: str
    depart: date
    ret: date
    price: int
    airline: str
    stops: int
    minutes: int  # one-way duration
    kind: str  # "anchor" | "fri" | "five" | "flex" | "long"

    @property
    def nights(self) -> int:
        return (self.ret - self.depart).days


class MockWorld:
    """Deterministic fake fare universe for one catalog."""

    def __init__(
        self,
        catalog: Catalog,
        settings: Settings,
        *,
        seed: int = DEFAULT_MOCK_SEED,
        price_overrides: Mapping[str, float] | None = None,
        no_service: Iterable[str] = MOCK_NO_SERVICE,
        variation: float = 0.045,
    ) -> None:
        self.catalog = catalog
        self.settings = settings
        self.seed = seed
        self.price_overrides = {k.upper(): float(v) for k, v in (price_overrides or {}).items()}
        self.no_service = frozenset(no_service)
        self.variation = float(variation)
        self.flex_enabled = settings.search.flex.enabled
        self._base: dict[str, float] = {}

    # ---- route properties (constant across days) ---------------------------------------
    def _iso2(self, city: str) -> str:
        return self.catalog.city(city).iso2

    def _km(self, origin: str, city: str) -> float:
        return route_distance_km(self.catalog.origin(origin), self.catalog.city(city))

    def route_exists(self, origin: str, city: str) -> bool:
        iso2 = self._iso2(city)
        if iso2 in self.no_service:
            return False
        p = 0.93
        if iso2 in PACIFIC_MICROSTATES:
            p = 0.55
        elif iso2 in REMOTE_ISLANDS:
            p = 0.8
        if origin == "DCA" and self._km(origin, city) > 9000:
            p -= 0.1
        return unit(self.seed, "exists", origin, city) < p

    def flex_only(self, origin: str, city: str) -> bool:
        iso2 = self._iso2(city)
        p = 0.35 if iso2 in PACIFIC_MICROSTATES or iso2 in REMOTE_ISLANDS else 0.04
        return unit(self.seed, "flex-only", origin, city) < p

    def in_bulk(self, origin: str, city: str) -> bool:
        """Route appears in the Stage-1 ``prices_for_dates`` sweep (else only gap-fill finds it)."""
        if not self.route_exists(origin, city):
            return False
        iso2 = self._iso2(city)
        p = 0.3 if iso2 in PACIFIC_MICROSTATES else (0.8 if self._km(origin, city) < 9000 else 0.6)
        return unit(self.seed, "bulk", origin, city) < p

    def in_latest(self, origin: str, city: str) -> bool:
        """Route appears in the Stage-1 ``get_latest_prices`` sweep."""
        return self.route_exists(origin, city) and unit(self.seed, "latest", origin, city) < 0.55

    def in_explore(self, origin: str, city: str) -> bool:
        """Route appears in SerpApi explore results for its origin."""
        return self.in_bulk(origin, city) and unit(self.seed, "explore", origin, city) < 0.2

    def base_price(self, origin: str, city: str) -> float:
        key = route_key(origin, city)
        if key not in self._base:
            c = self.catalog.city(city)
            self._base[key] = base_fare(
                self.catalog.origin(origin), c, self.catalog.nation(c.iso2), seed=self.seed
            )
        return self._base[key]

    # ---- daily offers --------------------------------------------------------------------
    def offers(self, origin: str, city: str, day: date) -> list[MockOffer]:
        """All itineraries the fake providers know for this route today (may include rejects)."""
        if not self.route_exists(origin, city):
            return []
        c = self.catalog.city(city)
        nation = self.catalog.nation(c.iso2)
        km = self._km(origin, city)
        stops = typical_stops(km, c.iso2, self.seed, origin, city)
        minutes = one_way_minutes(km, stops, self.seed, origin, city)
        airline = pick_carrier(nation.region, self.seed, origin, city)
        dest_airport = c.airports[int(unit(self.seed, "arr", origin, city) * len(c.airports))]
        move = 1.0 + self.variation * signed(self.seed, "day", day.isoformat(), origin, city)
        weekly = 1.0 + 0.02 * math.sin(2 * math.pi * (day.weekday() + 7 * unit(self.seed, "phase", city)) / 7)
        mult = self.price_overrides.get(route_key(origin, city), 1.0)
        base = self.base_price(origin, city) * move * weekly * mult

        weeks = 3 + int(unit(self.seed, "weeks", day.isoformat(), origin, city) * 10)
        thu = next_weekday(day + timedelta(days=7 * weeks), 3)
        plan: list[tuple[str, date, date, float]] = []
        if not self.flex_only(origin, city):
            plan += [
                ("anchor", thu, thu + timedelta(days=4), 1.00),  # Thu -> Mon, 4 nights
                ("fri", thu + timedelta(days=1), thu + timedelta(days=4), 1.04),  # Fri -> Mon, 3 nights
                ("five", thu + timedelta(days=7), thu + timedelta(days=12), 1.07),  # Thu -> Tue, 5 nights
            ]
        if self.flex_enabled or self.flex_only(origin, city):
            factor = 0.98 if self.flex_only(origin, city) else 1.02
            plan.append(("flex", thu + timedelta(days=1), thu + timedelta(days=8), factor))  # Fri -> Fri, 7
        if unit(self.seed, "long", origin, city) < 0.5:
            plan.append(("long", thu, thu + timedelta(days=10), 0.90))  # rejected: 10 nights
        return [
            MockOffer(origin, city, dest_airport, dep, ret, max(49, round(base * f)), airline, stops, minutes, kind)
            for kind, dep, ret, f in plan
        ]

    # ---- provider payloads ---------------------------------------------------------------
    @cached_property
    def _tz(self) -> dict[str, ZoneInfo | None]:
        out: dict[str, ZoneInfo | None] = {}
        for c in self.catalog.cities():
            try:
                out[c.code] = ZoneInfo(c.tz) if c.tz else None
            except Exception:  # unknown zone / no tzdata: fall back to UTC offsets
                out[c.code] = None
        try:
            out["__origin__"] = ZoneInfo(_US_EAST)
        except Exception:
            out["__origin__"] = None
        return out

    def _stamp(self, d: date, hh: int, mm: int, tz: ZoneInfo | None) -> str:
        local = datetime(d.year, d.month, d.day, hh, mm)
        if tz is None:
            return local.strftime("%Y-%m-%dT%H:%M:00+00:00")
        return local.replace(tzinfo=tz).isoformat()

    def _dates_row(self, o: MockOffer, *, origin_airport: str | None) -> dict[str, Any]:
        metro = self.catalog.origin(o.origin).metro
        dep_h = 17 + int(unit(self.seed, "dep-h", o.origin, o.city) * 6)
        ret_h = 7 + int(unit(self.seed, "ret-h", o.origin, o.city) * 10)
        row: dict[str, Any] = {
            "origin": metro,
            "destination": o.city,
            "destination_airport": o.dest_airport,
            "price": o.price,
            "airline": o.airline,
            "flight_number": str(100 + int(unit(self.seed, "fn", o.origin, o.city, o.kind) * 8900)),
            "departure_at": self._stamp(o.depart, dep_h, 5 * (o.price % 12), self._tz.get("__origin__")),
            "return_at": self._stamp(o.ret, ret_h, 5 * ((o.price // 7) % 12), self._tz.get(o.city)),
            "transfers": o.stops,
            "return_transfers": o.stops,
            "duration": 2 * o.minutes,
            "duration_to": o.minutes,
            "duration_back": o.minutes,
            "link": f"/search/{o.origin}{o.depart:%d%m}{o.dest_airport}{o.ret:%d%m}1?t=mock{o.price}",
        }
        if origin_airport is not None:
            row["origin_airport"] = origin_airport
        return row

    def prices_for_dates_rows(self, origin: str, day: date, *, destination: str | None = None) -> list[dict[str, Any]]:
        """Bulk sweep (no destination) or one route (gap-fill), cheapest first."""
        rows: list[dict[str, Any]] = []
        if destination is not None:
            city = self.catalog.city_for_code(destination)
            if city is None:
                return []
            for o in self.offers(origin, city.code, day):
                rows.append(self._dates_row(o, origin_airport=origin))
        else:
            nyc = self.catalog.origin(origin).metro == "NYC"
            for city in self.catalog.cities():
                if not self.in_bulk(origin, city.code):
                    continue
                for o in self.offers(origin, city.code, day):
                    if o.kind in ("fri", "five"):
                        continue  # bulk carries the anchor fare; gap-fill sees every itinerary
                    no_airport = unit(self.seed, "no-airport", origin, city.code, o.kind) < 0.05
                    rows.append(self._dates_row(o, origin_airport=None if no_airport else origin))
                if nyc and unit(self.seed, "lga", origin, city.code) < 0.03:
                    offers = self.offers(origin, city.code, day)
                    if offers:  # LaGuardia is not monitored: the normalizer must reject it.
                        lga = offers[0]
                        cheaper = replace(lga, price=max(49, round(lga.price * 0.95)))
                        rows.append(self._dates_row(cheaper, origin_airport="LGA"))
        rows.sort(key=lambda r: (r["price"], r["destination"], r["departure_at"], r.get("origin_airport") or ""))
        return rows

    def latest_rows(self, origin: str, day: date, now: datetime) -> list[dict[str, Any]]:
        """``get_latest_prices`` sweep: slightly stale cached prices, cheapest first."""
        rows: list[dict[str, Any]] = []
        metro = self.catalog.origin(origin).metro
        for city in self.catalog.cities():
            if not self.in_latest(origin, city.code):
                continue
            km = self._km(origin, city.code)
            for o in self.offers(origin, city.code, day):
                if o.kind not in ("fri", "five", "flex"):
                    continue
                stale = 1.0 + 0.05 * unit(self.seed, "stale", day.isoformat(), origin, city.code, o.kind)
                business = unit(self.seed, "biz", origin, city.code, o.kind) < 0.03
                hours = 1 + int(unit(self.seed, "found", day.isoformat(), origin, city.code, o.kind) * 40)
                rows.append(
                    {
                        "origin": metro,
                        "destination": city.code,
                        "depart_date": o.depart.isoformat(),
                        "return_date": o.ret.isoformat(),
                        "value": round(o.price * stale * (3.1 if business else 1.0)),
                        "number_of_changes": o.stops,
                        "trip_class": 1 if business else 0,
                        "gate": "MockGate",
                        "found_at": iso_utc(ensure_utc(now) - timedelta(hours=hours)),
                        "distance": int(round(km)),
                        "actual": True,
                        "duration": 2 * o.minutes,
                    }
                )
        rows.sort(key=lambda r: (r["value"], r["destination"], r["depart_date"], r["return_date"]))
        return rows

    def explore_rows(self, origin: str, day: date) -> list[dict[str, Any]]:
        """SerpApi ``google_travel_explore`` destinations for one departure airport."""
        rows: list[dict[str, Any]] = []
        for city in self.catalog.cities():
            if not self.in_explore(origin, city.code):
                continue
            offers = {o.kind: o for o in self.offers(origin, city.code, day)}
            o = offers.get("fri") or offers.get("anchor")
            if o is None:
                continue
            nation = self.catalog.nation(city.iso2)
            price = round(o.price * (0.99 + 0.04 * unit(self.seed, "serp", day.isoformat(), origin, city.code)))
            rows.append(
                {
                    "name": city.name,
                    "country": nation.name,
                    "destination_airport": {"code": o.dest_airport},
                    "start_date": o.depart.isoformat(),
                    "end_date": o.ret.isoformat(),
                    "flight_price": price,
                    "airline": self.catalog.airline_name(o.airline) or o.airline,
                    "airline_code": o.airline,
                    "number_of_stops": o.stops,
                    "flight_duration": o.minutes,
                }
            )
        rows.sort(key=lambda r: (r["flight_price"], r["destination_airport"]["code"]))
        return rows


def _json(status: int, payload: Any, headers: Mapping[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, json=payload, headers=dict(headers or {}))


def _int_param(params: httpx.QueryParams, name: str, default: int) -> int:
    try:
        return max(1, int(params.get(name, default)))
    except (TypeError, ValueError):
        return default


def _latency_ms(kind: str, n: int, seed: int) -> float:
    """Deterministic lognormal-ish latency: p50 ~ 330 ms for gap-fill, slower bulk/SerpApi."""
    median = {"bulk": 820.0, "route": 330.0, "serpapi": 2300.0}.get(kind, 400.0)
    z = signed(seed, "lat", kind, n) * 1.2 + signed(seed, "lat2", kind, n) * 0.6
    return median * math.exp(0.45 * z)


def mock_transport(
    catalog: Catalog,
    settings: Settings,
    *,
    now: datetime,
    seed: int = DEFAULT_MOCK_SEED,
    price_overrides: Mapping[str, float] | None = None,
    world: MockWorld | None = None,
    clock: VirtualClock | None = None,
    inject_429_every: int = 0,
) -> httpx.MockTransport:
    """In-process transport emulating Travelpayouts + SerpApi for the UTC day of ``now``.

    Optional extras (beyond the §13 signature): ``price_overrides`` multiplies a route's prices
    (e.g. ``{"JFK-REK": 0.6}`` injects a 40 % drop), ``world`` reuses a prepared ``MockWorld``,
    ``clock`` is advanced by a simulated latency per request, and ``inject_429_every=N`` answers
    every N-th Travelpayouts request with HTTP 429 + ``Retry-After: 1``.
    """
    world = world or MockWorld(catalog, settings, seed=seed, price_overrides=price_overrides)
    now = ensure_utc(now)
    day = now.date()
    tp = urlparse(settings.travelpayouts.base_url)
    serp = urlparse(settings.serpapi.base_url)
    counter = itertools.count(1)
    tp_counter = itertools.count(1)

    def handler(request: httpx.Request) -> httpx.Response:
        n = next(counter)
        url = request.url
        params = url.params
        if url.host == tp.hostname and url.path.rstrip("/").endswith(("prices_for_dates", "get_latest_prices", "latest")):
            token = request.headers.get("X-Access-Token") or params.get("token")
            if not token:
                return _json(401, {"success": False, "data": None, "error": "Unauthorized"})
            if inject_429_every and next(tp_counter) % inject_429_every == 0:
                return _json(429, {"success": False, "error": "Too Many Requests"}, {"Retry-After": "1"})
            origin = (params.get("origin") or "").upper()
            limit = _int_param(params, "limit", 30)
            page = _int_param(params, "page", 1)
            known = origin in catalog.origin_codes
            if url.path.rstrip("/").endswith("prices_for_dates"):
                destination = params.get("destination")
                if clock is not None:
                    clock.advance(_latency_ms("route" if destination else "bulk", n, seed) / 1000.0)
                rows = world.prices_for_dates_rows(origin, day, destination=destination) if known else []
            else:
                if clock is not None:
                    clock.advance(_latency_ms("bulk", n, seed) / 1000.0)
                rows = world.latest_rows(origin, day, now) if known else []
            start = (page - 1) * limit
            return _json(200, {"success": True, "currency": "usd", "data": rows[start : start + limit]})

        if url.host == serp.hostname and url.path == (serp.path or "/search.json"):
            if not params.get("api_key"):
                return _json(401, {"error": "Invalid API key. Your API key should be here: https://serpapi.com/manage-api-key"})
            if params.get("engine") != "google_travel_explore":
                return _json(400, {"error": f"Unsupported engine: {params.get('engine')!r}"})
            if clock is not None:
                clock.advance(_latency_ms("serpapi", n, seed) / 1000.0)
            origin = (params.get("departure_id") or "").upper()
            rows = world.explore_rows(origin, day) if origin in catalog.origin_codes else []
            return _json(
                200,
                {
                    "search_metadata": {"id": f"mock-{origin}-{day.isoformat()}", "status": "Success"},
                    "search_parameters": {k: v for k, v in params.items() if k != "api_key"},
                    "destinations": rows,
                },
            )

        # Never echo the query string: it may carry an api_key.
        return _json(404, {"error": f"mock API has no route for {request.method} {url.host}{url.path}"})

    return httpx.MockTransport(handler)
