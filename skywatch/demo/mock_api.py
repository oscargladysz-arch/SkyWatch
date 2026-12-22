"""An in-process fake of Kiwi.com's MCP server for --mock-api, --seed-demo and the tests (ARCHITECTURE.md §13).

``mock_transport`` returns an ``httpx.MockTransport`` that answers in the format of the real server (§5.3), so the
whole live code path runs offline. Nothing here opens a socket. Every request gets the first answer that applies:

1. HTTP 403 with the ``closed`` profile, 404 for anything but a POST to ``kiwi.base_url``, 400 for a request without
   the headers of the protocol or without a JSON-RPC message.
2. ``initialize`` gets the protocol version, the notification ``notifications/initialized`` HTTP 202, and a method
   other than a call of ``search-flight`` a JSON-RPC error.
3. With the ``mixed`` profile one search in fifty gets HTTP 502 or an answer that reports a failure. The draw depends
   on the search and on the start of the run, so the same search in the same run always gets the same answer.
4. Arguments the real server does not know, or in another form than it wants, get an answer that reports a failure;
   dates in the past get an answer with an error text, as from the real server.
5. Otherwise the answer holds the at most 15 cheapest round trips of ``skywatch.demo.pricing`` for the search, with
   the prices of the day of the run. With ``mixed`` the cities of ``kiwi.self_transfer`` have offers only when a
   self-transfer is allowed and Havana has none. About one itinerary in thirty is a hidden-city ticket, and most of
   those to the big Nordic airports, where such tickets fill whole lists at the real server too. With ``generous``
   all flights are nonstop and as fast as they can be, on every day.

An itinerary has an id as from the real server: one part per flight of its tickets, joined by "|". The id of a
hidden-city ticket names one flight more than the itinerary shows.

Booking links are null, so no demo page leads to a booking. With a ``VirtualClock`` a search takes 0.3 to 2.5
simulated seconds and every other request 0.1; without a clock answers take no time.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

import httpx

from ..ingest.wire import MAX_RESULTS, PROTOCOL_VERSION, SEARCH_TOOL
from ..timeutil import ensure_utc, iso_utc
from .draw import unit
from .pricing import Query, RoundTrip, day_factor, round_trips

if TYPE_CHECKING:
    from ..catalog import Catalog
    from ..config import Settings
    from .flights import Leg, Legs

DEFAULT_MOCK_SEED = 7
MOCK_PROFILES: tuple[str, ...] = ("mixed", "generous", "closed")
NO_FARES_CITY = "HAV"

_FAILED_SEARCHES = 0.02
_HIDDEN_CITY_TICKETS = 0.03
_HIDDEN_CITY_HUBS = {"STO": 0.9, "CPH": 0.9, "HEL": 0.9}  # the share there
_SEARCH_SECONDS = (0.3, 2.5)
_QUICK_SECONDS = 0.1
_PAGE = "<!DOCTYPE html><title>{0}</title><h1>{0}</h1>"
_JSON = {"content-type": "application/json"}
_STREAM = {"content-type": "text/event-stream"}
_HTML = {"content-type": "text/html; charset=utf-8"}
_DAY = re.compile(r"[0-9]{2}/[0-9]{2}/[0-9]{4}")
_REQUIRED = ("flyFrom", "flyTo", "departureDate")
_ARGUMENTS: dict[str, type] = {
    "flyFrom": str,
    "flyTo": str,
    "departureDate": str,
    "departureDateTo": str,
    "returnDate": str,
    "returnDateTo": str,
    "nights_in_dst_from": int,
    "nights_in_dst_to": int,
    "max_fly_duration": int,
    "price_from": int,
    "dtime_from": int,
    "ret_dtime_to": int,
    "fly_days": str,
    "ret_fly_days": str,
    "adults": int,
    "cabinClass": str,
    "currency": str,
    "sort": str,
    "allow_self_transfer": bool,
    "allow_diff_airport_connection": bool,
}


class VirtualClock:
    """Simulated monotonic time: ``sleep`` advances it at once, so nothing waits.

    One clock serves one run: pass it as ``clock`` and its ``sleep`` as ``sleep`` to ``run_ingestion``, and the same
    clock to ``mock_transport``, whose answers advance it by the time they take.
    """

    def __init__(self, start: float = 1_000.0) -> None:
        self._start = float(start)
        self._now = float(start)

    def __call__(self) -> float:
        return self._now

    def sleep(self, seconds: float) -> None:
        """Advances the clock instead of waiting."""
        self.advance(seconds)

    def advance(self, seconds: float) -> None:
        """Moves the clock forward; raises ValueError for a negative step, as time.sleep does."""
        if seconds < 0:
            raise ValueError(f"a clock cannot go back ({seconds} s)")
        self._now += seconds

    @property
    def elapsed(self) -> float:
        """Seconds since the start."""
        return self._now - self._start


def mock_transport(
    catalog: Catalog,
    settings: Settings,
    *,
    now: datetime,
    seed: int = DEFAULT_MOCK_SEED,
    profile: str = "mixed",
    clock: VirtualClock | None = None,
) -> httpx.MockTransport:
    """An in-process transport that answers like the source for the run that starts at ``now``.

    Prices are those of the UTC day of ``now``; which searches fail depends on ``now`` itself. Every answer advances
    ``clock``. Raises ValueError for an unknown profile.
    """
    if profile not in MOCK_PROFILES:
        raise ValueError(f"unknown mock profile {profile!r}; choose one of {', '.join(MOCK_PROFILES)}")
    return httpx.MockTransport(_FakeSource(catalog, settings, now=now, seed=seed, profile=profile, clock=clock).handle)


class _Refused(Exception):
    """The arguments of a search are not what the server wants."""


class _FakeSource:
    """The fake server of one run."""

    def __init__(
        self,
        catalog: Catalog,
        settings: Settings,
        *,
        now: datetime,
        seed: int,
        profile: str,
        clock: VirtualClock | None,
    ) -> None:
        self._catalog = catalog
        self._url = httpx.URL(settings.kiwi.base_url)
        self._areas = settings.home_areas
        self._self_transfer = frozenset(settings.kiwi.self_transfer)
        self._run = iso_utc(now)
        self._today = ensure_utc(now).date()
        self._seed = seed
        self._profile = profile
        self._clock = clock

    def handle(self, request: httpx.Request) -> httpx.Response:
        """Answers one request and advances the clock by the time the answer takes."""
        status, headers, text, seconds = self._answer(request)
        if self._clock is not None:
            self._clock.advance(seconds)
        return httpx.Response(status, headers=headers, content=text.encode("utf-8"))

    def _answer(self, request: httpx.Request) -> tuple[int, dict[str, str], str, float]:
        """(HTTP status, headers, body, seconds it takes) by the rules of the module docstring."""
        if self._profile == "closed":
            return 403, _HTML, _PAGE.format("403 Forbidden"), _QUICK_SECONDS
        if request.method != "POST" or request.url != self._url:
            return 404, _HTML, _PAGE.format("404 Not Found"), _QUICK_SECONDS
        message = _message(request)
        if message is None:
            return 400, _JSON, _error(None, -32700, "not a JSON-RPC message with the headers of the protocol"), _QUICK_SECONDS
        method, request_id = message["method"], message.get("id")
        if method == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "skywatch-fake-source", "version": "1.0"},
            }
            return 200, _STREAM, _event(request_id, result), _QUICK_SECONDS
        if request.headers.get("mcp-protocol-version") != PROTOCOL_VERSION:
            return 400, _JSON, _error(request_id, -32600, "no session with this protocol version"), _QUICK_SECONDS
        if method == "notifications/initialized":
            return 202, {}, "", _QUICK_SECONDS
        params = message.get("params")
        if method != "tools/call" or not isinstance(params, Mapping) or params.get("name") != SEARCH_TOOL:
            return 200, _STREAM, _error(request_id, -32601, "no such method or tool", stream=True), _QUICK_SECONDS
        return self._search(request_id, params.get("arguments"))

    def _search(self, request_id: Any, arguments: Any) -> tuple[int, dict[str, str], str, float]:
        key = (self._seed, "search", json.dumps(arguments, sort_keys=True), self._run)
        low, high = _SEARCH_SECONDS
        seconds = low + (high - low) * unit(*key, "seconds")
        if self._profile == "mixed" and unit(*key, "fails") < _FAILED_SEARCHES:
            if unit(*key, "how") < 0.5:
                return 502, _HTML, _PAGE.format("502 Bad Gateway"), seconds
            return 200, _STREAM, _event(request_id, _failure("the search took too long")), seconds
        try:
            query, self_transfer, price_from = _read_arguments(arguments)
        except _Refused as exc:
            return 200, _STREAM, _event(request_id, _failure(f"Input validation error: {exc}")), _QUICK_SECONDS
        content: dict[str, Any] = {"query": f"{','.join(query.origins)} to {','.join(query.airports)}", "error": None}
        if query.depart_from < self._today:
            content.update(currency=None, passengers=None, resultsCount=0, itineraries=[], searchTimeMs=2)
            content["error"] = f"These dates are in the past: {query.depart_from}"
        else:
            itineraries = self._itineraries(query, self_transfer, price_from)
            content.update(
                currency="USD",
                passengers={"adults": 1, "children": 0, "infants": 0},
                resultsCount=len(itineraries),
                itineraries=itineraries,
                searchTimeMs=round(seconds * 1000),
            )
        text = f"{content['resultsCount']} results"  # the real server repeats the whole content here as a text
        result = {"content": [{"type": "text", "text": text}], "isError": False, "structuredContent": content}
        return 200, _STREAM, _event(request_id, result), seconds

    def _itineraries(self, query: Query, self_transfer: bool, price_from: int) -> list[dict[str, Any]]:
        """The cheapest round trips for the search that cost at least ``price_from``, at most MAX_RESULTS."""
        found = {city.code: city for city in map(self._catalog.city_for_code, query.airports) if city is not None}
        if len(found) != 1:
            return []
        (city,) = found.values()
        easy = self._profile == "generous"
        if not easy and (city.code == NO_FARES_CITY or (city.code in self._self_transfer and not self_transfer)):
            return []
        region = self._catalog.nation(city.iso2).region
        trips = round_trips(city, region, self._catalog.origins, self._areas, query, self._seed, easy=easy)
        factors = {trip.length: day_factor(city, trip.length, self._today, self._seed) for trip in trips}
        priced = [(int(trip.price * factors[trip.length] + 0.5), trip) for trip in trips]
        priced.sort(key=lambda item: item[0])  # stable, so equal prices keep the order of round_trips
        listed = [item for item in priced if item[0] >= price_from][:MAX_RESULTS]
        hidden = 0.0 if easy else _HIDDEN_CITY_HUBS.get(city.code, _HIDDEN_CITY_TICKETS)
        return [_itinerary(price, trip, self._seed, hidden) for price, trip in listed]


# ---- requests ------------------------------------------------------------------------------------


def _message(request: httpx.Request) -> dict[str, Any] | None:
    """The JSON-RPC message of a request that has the headers of the protocol, else None."""
    accept = request.headers.get("accept", "")
    if request.headers.get("content-type") != "application/json":
        return None
    if "application/json" not in accept or "text/event-stream" not in accept:
        return None
    try:
        message = json.loads(request.content)
    except ValueError:
        return None
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return None
    return message


def _read_arguments(raw: Any) -> tuple[Query, bool, int]:
    """(the query, whether a self-transfer is allowed, the lowest price); _Refused for anything else."""
    if not isinstance(raw, dict):
        raise _Refused("no arguments")
    for name, value in raw.items():
        if name not in _ARGUMENTS:
            raise _Refused(f"unknown argument {name}")
        if type(value) is not _ARGUMENTS[name]:
            raise _Refused(f"{name} must be {_ARGUMENTS[name].__name__}")
    for name in _REQUIRED:
        if name not in raw:
            raise _Refused(f"{name} is required")
    if raw.get("adults", 1) != 1 or raw.get("cabinClass", "M") != "M" or raw.get("sort", "price") != "price":
        raise _Refused("the fake source knows one adult, economy and the order by price")
    if raw.get("currency") != "USD":
        raise _Refused("the fake source has prices in USD only")
    depart_from = _day(raw["departureDate"])
    return_from = _day(raw["returnDate"]) if "returnDate" in raw else None
    nights = (raw.get("nights_in_dst_from"), raw.get("nights_in_dst_to"))
    if nights[0] is None or nights[1] is None or not 0 <= nights[0] <= nights[1]:
        raise _Refused("nights_in_dst_from and nights_in_dst_to must be a range")
    query = Query(
        origins=_codes(raw["flyFrom"]),
        airports=_codes(raw["flyTo"]),
        depart_from=depart_from,
        depart_to=_day(raw["departureDateTo"]) if "departureDateTo" in raw else depart_from,
        return_from=return_from,
        return_to=_day(raw["returnDateTo"]) if "returnDateTo" in raw else return_from,
        nights_min=nights[0],
        nights_max=nights[1],
        depart_weekdays=_weekdays(raw.get("fly_days")),
        return_weekdays=_weekdays(raw.get("ret_fly_days")),
        max_minutes=raw["max_fly_duration"] * 60 if "max_fly_duration" in raw else None,
        depart_hour_from=_hour(raw.get("dtime_from", 0)),
        return_hour_to=_hour(raw.get("ret_dtime_to", 23)),
    )
    if query.depart_to < query.depart_from or (query.return_from and query.return_to and query.return_to < query.return_from):
        raise _Refused("a range of dates ends before it begins")
    self_transfer = raw.get("allow_self_transfer", True) and raw.get("allow_diff_airport_connection", True)
    price_from = raw.get("price_from", 0)
    if price_from < 0:
        raise _Refused("price_from must be at least 0")
    return query, self_transfer, price_from


def _day(value: str) -> date:
    if not _DAY.fullmatch(value):
        raise _Refused(f"{value!r} is not a date written dd/mm/yyyy")
    try:
        return date(int(value[6:]), int(value[3:5]), int(value[:2]))
    except ValueError as exc:
        raise _Refused(f"there is no day {value}") from exc


def _hour(value: int) -> int:
    if not 0 <= value <= 23:
        raise _Refused(f"{value} is not an hour from 0 to 23")
    return value


def _codes(value: str) -> tuple[str, ...]:
    if len(value) > 100 or not re.fullmatch(r"[A-Z0-9]{3}(,[A-Z0-9]{3})*", value):
        raise _Refused(f"{value!r} is not a list of codes")
    return tuple(value.split(","))


def _weekdays(value: str | None) -> frozenset[int] | None:
    """date.weekday() numbers; the server counts from Sunday = 0."""
    if value is None:
        return None
    if not re.fullmatch(r"[0-6](,[0-6])*", value):
        raise _Refused(f"{value!r} is not a list of weekdays")
    return frozenset((int(day) - 1) % 7 for day in value.split(","))


# ---- answers -------------------------------------------------------------------------------------


def _event(request_id: Any, result: Mapping[str, Any]) -> str:
    message = json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}, separators=(",", ":"))
    return f"event: message\r\ndata: {message}\r\n\r\n"


def _error(request_id: Any, code: int, message: str, *, stream: bool = False) -> str:
    text = json.dumps({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}})
    return f"event: message\r\ndata: {text}\r\n\r\n" if stream else text


def _failure(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}


def _itinerary(price: int, trip: RoundTrip, seed: int, hidden_share: float) -> dict[str, Any]:
    flights = [f"{leg.number} {leg.departs.isoformat()}" for leg in (*trip.outbound, *trip.inbound)]
    if unit(seed, "hidden city", *flights) < hidden_share:
        flights.append("the flight you would have to skip")
    ident = "|".join(hashlib.sha256(flight.encode("utf-8")).hexdigest()[:24] for flight in flights)
    outbound, inbound = _direction(trip.outbound), _direction(trip.inbound)
    return {
        "id": ident,
        "tripType": "return",
        "price": float(price),
        "priceFormatted": f"{price} USD",
        "totalDurationSeconds": outbound["durationSeconds"] + inbound["durationSeconds"],
        "bookingUrl": None,
        "baggage": {
            "personalItem": 1,
            "cabinBag": int(unit(seed, "cabin bag", ident) < 0.7),
            "checkedBag": int(unit(seed, "checked bag", ident) < 0.35),
        },
        "outbound": outbound,
        "inbound": inbound,
    }


def _direction(legs: Legs) -> dict[str, Any]:
    first, last = legs[0], legs[-1]
    return {
        "from": first.origin,
        "to": last.dest,
        "departureTime": _local(first.departs),
        "arrivalTime": _local(last.arrives),
        "durationSeconds": round(last.arrives.timestamp() - first.departs.timestamp()),
        "stops": len(legs) - 1,
        "route": [first.origin, *(leg.dest for leg in legs)],
        "cabinClass": "Economy",
        "segments": [_segment(leg) for leg in legs],
    }


def _segment(leg: Leg) -> dict[str, Any]:
    return {
        "from": leg.origin,
        "to": leg.dest,
        "departureTime": _local(leg.departs),
        "arrivalTime": _local(leg.arrives),
        "durationSeconds": leg.minutes * 60,
        "carrier": leg.number[:2],
        "carrierName": leg.airline,
        "flightNumber": leg.number,
        "cabinClass": "Economy",
    }


def _local(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S")
