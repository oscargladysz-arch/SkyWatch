"""Provider rows -> ``Fare`` (ARCHITECTURE.md §5.3 attribution, §5.4 filters and dedup).

Three verified row shapes are accepted (see §5.2); unknown fields are ignored:

* Travelpayouts ``prices_for_dates``: ``origin``/``destination`` (city codes), ``origin_airport``/
  ``destination_airport``, ``price``, ``airline``, ``departure_at``/``return_at`` (local ISO
  datetimes), ``transfers``/``return_transfers``, ``duration_to``, ``link``.
* Travelpayouts ``get_latest_prices``: ``origin``/``destination`` (city level, no airports),
  ``depart_date``/``return_date``, ``value``, ``number_of_changes``, ``trip_class``, ``found_at``.
* SerpApi ``google_travel_explore`` destinations: ``destination_airport.code``, ``start_date``/
  ``end_date``, ``flight_price``, ``airline_code``, ``number_of_stops``, ``flight_duration``.
  Explore queries name exactly one departure airport, so rows are attributed to it.

Attribution never invents airport-level prices: an explicit ``origin_airport`` wins (a
non-monitored one such as LGA rejects the row); a metro-level row (``NYC``/``WAS``/``PHL``) is
attributed only to the single airport that was queried.

``Fare.duration_minutes`` is the outbound flight time when the provider reports it
(``duration_to`` / SerpApi ``flight_duration``); ``get_latest_prices`` durations are ambiguous
(round trip vs one way), so they are not used.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from ..catalog import Catalog
from ..config import SearchSettings
from ..links import aviasales_link, google_flights_link
from ..models import Fare, FareSource
from ..timeutil import iso_utc, parse_iso
from . import filters

SOURCE_DATES: FareSource = "travelpayouts_dates"
SOURCE_LATEST: FareSource = "travelpayouts_latest"
SOURCE_SERPAPI: FareSource = "serpapi_explore"


def _code(value: Any) -> str:
    return value.strip().upper() if isinstance(value, str) else ""


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _price(value: Any) -> int | None:
    """Whole USD (round half up); None when missing or not a finite number."""
    if value is None or isinstance(value, bool):
        return None
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(x):
        return None
    return int(math.floor(x + 0.5))


def _found_at(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return iso_utc(parse_iso(value))
    except ValueError:
        return None


def attribute_origin(
    row_origin: Any,
    row_origin_airport: Any,
    queried: str | None,
    catalog: Catalog,
) -> tuple[str | None, bool]:
    """§5.3 origin attribution -> ``(origin_airport or None, attributed_via_metro)``."""
    monitored = catalog.origin_codes
    airport = _code(row_origin_airport)
    if airport:  # an explicit airport is authoritative: monitored or rejected
        return (airport, False) if airport in monitored else (None, False)
    origin = _code(row_origin)
    if origin in monitored:
        return origin, False
    q = _code(queried)
    if origin and q in monitored and origin == catalog.origin(q).metro:
        return q, True
    return None, False


@dataclass(slots=True)
class Normalizer:
    """Turns provider rows into qualifying ``Fare`` objects and counts every outcome in ``stats``.

    ``stats`` keys: ``rows_received``, ``rows_kept``, ``rows_metro_attributed`` (kept fares whose
    origin came from metro attribution) and ``rejected_<reason>`` (see ``filters.REJECT_REASONS``).
    """

    catalog: Catalog
    search: SearchSettings
    today: date
    observed_at: str  # ISO UTC of the run start
    stats: Counter[str] = field(default_factory=Counter)

    # ---- provider adapters -------------------------------------------------------------------
    def tp_dates(self, row: Mapping[str, Any], *, queried_origin: str) -> Fare | None:
        transfers = [t for t in (_int_or_none(row.get("transfers")), _int_or_none(row.get("return_transfers"))) if t is not None]
        return self._build(
            source=SOURCE_DATES,
            queried=queried_origin,
            row_origin=row.get("origin"),
            row_origin_airport=row.get("origin_airport"),
            dest_airport=row.get("destination_airport"),
            dest_city=row.get("destination"),
            price=row.get("price"),
            depart=row.get("departure_at"),
            ret=row.get("return_at"),
            trip_class=row.get("trip_class"),
            airline=row.get("airline"),
            stops=max(transfers) if transfers else None,
            duration=_int_or_none(row.get("duration_to")),
            found_at=None,
            link=row.get("link"),
        )

    def tp_latest(self, row: Mapping[str, Any], *, queried_origin: str) -> Fare | None:
        return self._build(
            source=SOURCE_LATEST,
            queried=queried_origin,
            row_origin=row.get("origin"),
            row_origin_airport=row.get("origin_airport"),  # not in the v3 payload; honoured if present
            dest_airport=row.get("destination_airport"),
            dest_city=row.get("destination"),
            price=row.get("value"),
            depart=row.get("depart_date"),
            ret=row.get("return_date"),
            trip_class=row.get("trip_class"),
            airline=None,
            stops=_int_or_none(row.get("number_of_changes")),
            duration=None,
            found_at=_found_at(row.get("found_at")),
            link=None,
        )

    def serpapi(self, row: Mapping[str, Any], *, queried_origin: str) -> Fare | None:
        airport = row.get("destination_airport")
        return self._build(
            source=SOURCE_SERPAPI,
            queried=queried_origin,
            row_origin=queried_origin,  # departure_id named exactly this airport
            row_origin_airport=None,
            dest_airport=airport.get("code") if isinstance(airport, Mapping) else None,
            dest_city=None,
            price=row.get("flight_price"),
            depart=row.get("start_date"),
            ret=row.get("end_date"),
            trip_class=None,
            airline=row.get("airline_code"),
            stops=_int_or_none(row.get("number_of_stops")),
            duration=_int_or_none(row.get("flight_duration")),
            found_at=None,
            link=None,
        )

    # ---- core -------------------------------------------------------------------------------
    def _reject(self, reason: str) -> None:
        self.stats[f"rejected_{reason}"] += 1
        return None

    def _build(
        self,
        *,
        source: FareSource,
        queried: str,
        row_origin: Any,
        row_origin_airport: Any,
        dest_airport: Any,
        dest_city: Any,
        price: Any,
        depart: Any,
        ret: Any,
        trip_class: Any,
        airline: Any,
        stops: int | None,
        duration: int | None,
        found_at: str | None,
        link: Any,
    ) -> Fare | None:
        self.stats["rows_received"] += 1
        origin, via_metro = attribute_origin(row_origin, row_origin_airport, queried, self.catalog)
        if origin is None:
            return self._reject(filters.ORIGIN)
        arrival = _code(dest_airport) or None
        city = self.catalog.city_for_code(arrival) or self.catalog.city_for_code(_code(dest_city))
        if city is None:
            return self._reject(filters.UNMONITORED)
        if not ret:
            return self._reject(filters.ONE_WAY)
        price_usd = _price(price)
        if price_usd is None or price_usd <= 0:
            return self._reject(filters.PRICE)
        if not filters.cabin_ok(trip_class, self.search):
            return self._reject(filters.CABIN)
        window, nights, weekday_match, reason = filters.classify_trip(
            str(depart or ""), str(ret), self.search, today=self.today
        )
        if reason is not None or window is None or nights is None:
            return self._reject(reason or filters.DATES)
        carrier = _code(airline) or None
        if filters.carrier_blocked(carrier, self.search):
            return self._reject(filters.CARRIER)
        if filters.stops_exceeded(stops, self.search):
            return self._reject(filters.STOPS)

        depart_day, return_day = str(depart)[:10], str(ret)[:10]
        self.stats["rows_kept"] += 1
        if via_metro:
            self.stats["rows_metro_attributed"] += 1
        return Fare(
            origin=origin,
            city=city.code,
            price_usd=price_usd,
            depart_date=depart_day,
            return_date=return_day,
            nights=nights,
            window=window,
            source=source,
            observed_at=self.observed_at,
            google_flights_link=google_flights_link(origin, arrival or city.code, depart_day, return_day),
            dest_airport=arrival,
            airline=carrier,
            stops=stops,
            duration_minutes=duration if duration and duration > 0 else None,
            found_at=found_at,
            aviasales_link=aviasales_link(link) if isinstance(link, str) else None,
            weekday_match=weekday_match,
        )


def dedup_fares(fares: Iterable[Fare]) -> list[Fare]:
    """Cheapest fare per ``(route, depart_date, return_date)``; equal prices prefer the source order
    ``travelpayouts_dates > travelpayouts_latest > serpapi_explore`` (``Fare.sort_key``). The first
    row wins a complete tie. Output is sorted by (route, depart, return)."""
    best: dict[tuple[str, str, str], Fare] = {}
    for fare in fares:
        k = (fare.key, fare.depart_date, fare.return_date)
        current = best.get(k)
        if current is None or fare.sort_key() < current.sort_key():
            best[k] = fare
    return [best[k] for k in sorted(best)]
