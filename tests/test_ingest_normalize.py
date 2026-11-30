"""Provider rows -> Fare: attribution (§5.3), filters and dedup (§5.4). skywatch.ingest.normalize."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from skywatch.catalog import Catalog, load_catalog
from skywatch.config import SearchSettings, load_settings
from skywatch.ingest.normalize import Normalizer, attribute_origin, dedup_fares
from skywatch.models import Fare

FIXTURES = Path(__file__).parent / "fixtures" / "ingest"
TODAY = date(2026, 11, 29)
OBSERVED = "2026-11-29T18:00:07Z"


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def catalog() -> Catalog:
    return load_catalog()


@pytest.fixture(scope="module")
def search() -> SearchSettings:
    return load_settings().search


@pytest.fixture
def norm(catalog: Catalog, search: SearchSettings) -> Normalizer:
    return Normalizer(catalog=catalog, search=search, today=TODAY, observed_at=OBSERVED)


def rejected(n: Normalizer) -> dict[str, int]:
    return {k.removeprefix("rejected_"): v for k, v in n.stats.items() if k.startswith("rejected_")}


# ---- attribution -------------------------------------------------------------------------------
def test_attribution_rules(catalog: Catalog) -> None:
    # 1. An explicit monitored origin_airport wins, whatever was queried.
    assert attribute_origin("NYC", "JFK", "EWR", catalog) == ("JFK", False)
    # An explicit non-monitored airport rejects the row even if its metro matches the query.
    assert attribute_origin("NYC", "LGA", "JFK", catalog) == (None, False)
    # 2. A monitored airport code in `origin`.
    assert attribute_origin("EWR", None, "JFK", catalog) == ("EWR", False)
    assert attribute_origin("PHL", None, "PHL", catalog) == ("PHL", False)
    # 3. A metro row is attributed only to the airport that was queried.
    assert attribute_origin("NYC", None, "JFK", catalog) == ("JFK", True)
    assert attribute_origin("NYC", None, "EWR", catalog) == ("EWR", True)
    assert attribute_origin("WAS", None, "IAD", catalog) == ("IAD", True)
    assert attribute_origin("WAS", None, "DCA", catalog) == ("DCA", True)
    # ... and never to an airport outside that metro.
    assert attribute_origin("NYC", None, "PHL", catalog) == (None, False)
    assert attribute_origin("WAS", None, "JFK", catalog) == (None, False)
    assert attribute_origin("BOS", None, "JFK", catalog) == (None, False)
    assert attribute_origin(None, None, "JFK", catalog) == (None, False)


# ---- Travelpayouts prices_for_dates ---------------------------------------------------------------
def test_prices_for_dates_rows(norm: Normalizer) -> None:
    rows = load_fixture("tp_prices_for_dates.json")["data"]
    fares = [f for f in (norm.tp_dates(r, queried_origin="JFK") for r in rows) if f is not None]
    by_city = {f.city: f for f in fares}
    assert sorted(by_city) == ["AMS", "BCN", "REK", "TYO"]

    bcn = by_city["BCN"]
    assert bcn == Fare(
        origin="JFK",
        city="BCN",
        price_usd=512,
        depart_date="2027-01-14",
        return_date="2027-01-18",
        nights=4,
        window="strict",
        source="travelpayouts_dates",
        observed_at=OBSERVED,
        google_flights_link="https://www.google.com/travel/flights?q=Flights+to+BCN+from+JFK+on+2027-01-14+through+2027-01-18",
        dest_airport="BCN",
        airline="TP",
        stops=2,  # max(outbound 1, return 2)
        duration_minutes=600,  # outbound flight time
        found_at=None,
        aviasales_link="https://www.aviasales.com/search/JFK1401BCN18011?t=TP16",
        weekday_match=True,
    )
    tyo = by_city["TYO"]  # destination_airport NRT resolves to the TYO city
    assert (tyo.dest_airport, tyo.price_usd, tyo.nights, tyo.weekday_match) == ("NRT", 900, 4, True)
    assert "Flights+to+NRT+from+JFK" in tyo.google_flights_link
    rek = by_city["REK"]  # metro row (no origin_airport) attributed to the queried airport
    assert (rek.origin, rek.dest_airport, rek.nights) == ("JFK", "KEF", 4)
    assert by_city["AMS"].window == "flex" and by_city["AMS"].nights == 7

    assert rejected(norm) == {"origin": 1, "duration": 1, "unmonitored": 1, "one_way": 1, "price": 1}
    assert norm.stats["rows_received"] == len(rows) == 9
    assert norm.stats["rows_kept"] == 4
    assert norm.stats["rows_metro_attributed"] == 1


def test_gateway_destination_maps_to_microstate(norm: Normalizer, catalog: Catalog) -> None:
    rows = load_fixture("tp_prices_for_dates.json")["data"]
    fare = norm.tp_dates(rows[0], queried_origin="JFK")
    assert fare is not None and fare.city == "BCN"
    assert catalog.nation_for_city(fare.city).iso2 == "AD"  # Barcelona is Andorra's gateway


def test_destination_city_code_used_when_airport_unknown(norm: Normalizer) -> None:
    row = {
        "origin": "WAS",
        "destination": "TYO",
        "destination_airport": "XXX",
        "price": 1001,
        "departure_at": "2027-02-12T10:00:00-05:00",
        "return_at": "2027-02-16T10:00:00+09:00",
    }
    fare = norm.tp_dates(row, queried_origin="IAD")
    assert fare is not None
    assert (fare.origin, fare.city, fare.dest_airport, fare.stops, fare.airline) == ("IAD", "TYO", "XXX", None, None)


def test_currency_and_cabin_and_carrier_and_stops(catalog: Catalog, search: SearchSettings) -> None:
    strict = replace(search, blocked_carriers=("TP",), max_stops=1)
    n = Normalizer(catalog=catalog, search=strict, today=TODAY, observed_at=OBSERVED)
    rows = load_fixture("tp_prices_for_dates.json")["data"]
    assert n.tp_dates(rows[0], queried_origin="JFK") is None  # TP blocked
    assert n.tp_dates({**rows[0], "airline": "IB"}, queried_origin="JFK") is None  # 2 stops > 1
    assert n.tp_dates({**rows[0], "airline": "IB", "return_transfers": 1}, queried_origin="JFK") is not None
    assert n.tp_dates({**rows[0], "airline": "IB", "return_transfers": 1, "trip_class": 2}, queried_origin="JFK") is None
    assert rejected(n) == {"carrier": 1, "stops": 1, "cabin": 1}


# ---- Travelpayouts get_latest_prices -------------------------------------------------------------
def test_get_latest_prices_rows(norm: Normalizer) -> None:
    rows = load_fixture("tp_get_latest_prices.json")["data"]
    fares = [f for f in (norm.tp_latest(r, queried_origin="EWR") for r in rows) if f is not None]
    assert [f.city for f in fares] == ["BCN", "DXB"]
    bcn, dxb = fares
    assert (bcn.origin, bcn.source, bcn.price_usd, bcn.stops, bcn.airline, bcn.dest_airport) == (
        "EWR",
        "travelpayouts_latest",
        530,
        1,
        None,
        None,
    )
    assert bcn.found_at == "2026-11-28T10:11:12Z"  # +04:00 offset normalised to UTC
    assert bcn.duration_minutes is None  # undocumented semantics: not used
    assert "Flights+to+BCN+from+EWR" in bcn.google_flights_link  # city code when no airport
    assert (dxb.price_usd, dxb.nights, dxb.window, dxb.found_at) == (640, 3, "strict", "2026-11-28T03:30:00Z")
    assert rejected(norm) == {"cabin": 1}  # trip_class 1 (business)
    assert norm.stats["rows_metro_attributed"] == 2


# ---- SerpApi -----------------------------------------------------------------------------------
def test_serpapi_rows(norm: Normalizer) -> None:
    rows = load_fixture("serpapi_explore.json")["destinations"]
    fares = [f for f in (norm.serpapi(r, queried_origin="JFK") for r in rows) if f is not None]
    assert [f.city for f in fares] == ["BCN", "TYO"]
    bcn, tyo = fares
    assert (bcn.origin, bcn.source, bcn.price_usd, bcn.nights, bcn.window) == ("JFK", "serpapi_explore", 498, 3, "strict")
    assert (bcn.airline, bcn.stops, bcn.duration_minutes, bcn.dest_airport) == ("TP", 1, 600, "BCN")
    assert bcn.weekday_match is True  # Fri -> Mon
    assert (tyo.dest_airport, tyo.city) == ("HND", "TYO")
    assert rejected(norm) == {"unmonitored": 1, "duration": 1}  # LAX; 2-night Reykjavik
    assert norm.stats["rows_metro_attributed"] == 0


def test_serpapi_one_week_trips_are_kept_as_flex(norm: Normalizer) -> None:
    # travel_duration=2 ("1 week") returns Sat -> Sat trips: 7 nights, the flex window. Weekend trips
    # (travel_duration=1) are Fri -> Sun, 2 nights, and never fit: the first live run kept none.
    week = {"destination_airport": {"code": "AMS"}, "start_date": "2027-04-10", "end_date": "2027-04-17", "flight_price": 512}
    weekend = {"destination_airport": {"code": "AMS"}, "start_date": "2027-04-09", "end_date": "2027-04-11", "flight_price": 389}
    fare = norm.serpapi(week, queried_origin="EWR")
    assert fare is not None and (fare.city, fare.nights, fare.window, fare.source) == ("AMS", 7, "flex", "serpapi_explore")
    assert norm.serpapi(weekend, queried_origin="EWR") is None
    assert rejected(norm) == {"duration": 1}


def test_malformed_rows_are_counted_not_raised(norm: Normalizer) -> None:
    assert norm.tp_dates({}, queried_origin="JFK") is None
    assert norm.tp_dates({"origin": "JFK", "destination": "BCN", "price": "abc", "return_at": "2027-01-18"}, queried_origin="JFK") is None
    assert norm.serpapi({"destination_airport": "BCN"}, queried_origin="JFK") is None
    assert norm.tp_latest({"origin": "NYC", "destination": "BCN", "value": 300, "depart_date": "x", "return_date": "2027-01-18"}, queried_origin="JFK") is None
    assert rejected(norm) == {"origin": 1, "price": 1, "unmonitored": 1, "dates": 1}
    assert norm.stats["rows_received"] == 4 and norm.stats["rows_kept"] == 0


# ---- dedup -------------------------------------------------------------------------------------
def _fare(price: int, source: str, *, origin: str = "JFK", city: str = "BCN", depart: str = "2027-01-14", ret: str = "2027-01-18") -> Fare:
    return Fare(
        origin=origin, city=city, price_usd=price, depart_date=depart, return_date=ret, nights=4,
        window="strict", source=source, observed_at=OBSERVED, google_flights_link="x",  # type: ignore[arg-type]
    )


def test_dedup_keeps_cheapest_and_prefers_source_order() -> None:
    fares = [
        _fare(520, "travelpayouts_dates"),
        _fare(498, "serpapi_explore"),
        _fare(530, "travelpayouts_latest"),
        _fare(400, "travelpayouts_latest", origin="EWR"),
        _fare(400, "serpapi_explore", origin="EWR"),
        _fare(400, "travelpayouts_dates", origin="EWR"),
        _fare(450, "travelpayouts_dates", depart="2027-01-15"),
    ]
    out = dedup_fares(fares)
    assert [(f.key, f.depart_date, f.price_usd, f.source) for f in out] == [
        ("EWR-BCN", "2027-01-14", 400, "travelpayouts_dates"),
        ("JFK-BCN", "2027-01-14", 498, "serpapi_explore"),
        ("JFK-BCN", "2027-01-15", 450, "travelpayouts_dates"),
    ]
    assert dedup_fares(reversed(fares)) == out  # order independent


def test_dedup_full_tie_keeps_first_seen() -> None:
    a = replace(_fare(400, "travelpayouts_dates"), airline="AA")
    b = replace(_fare(400, "travelpayouts_dates"), airline="BA")
    assert dedup_fares([a, b]) == [a]
