"""The fake source (ARCHITECTURE.md §13): skywatch.demo.mock_api with the prices and flights behind it.

The searches are written out as the messages of §5.3 and the answers are read as plain JSON, so these tests do not
lean on the client. Only the tests of a whole round send their searches through run_ingestion.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import sys
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any, NamedTuple
from zoneinfo import ZoneInfo

import httpx
import pytest

from skywatch.catalog import Catalog, load_catalog
from skywatch.demo.flights import flight
from skywatch.demo.mock_api import VirtualClock, mock_transport
from skywatch.ingest.pipeline import run_ingestion
from skywatch.ingest.wire import WireError, parse_search
from skywatch.models import IngestResult, Offer
from skywatch.paths import ROOT
from skywatch.trips import misfit, trip_universe
from tests.fixtures.core import NOW, make_ctx, make_settings, small_catalog

URL = "https://kiwi.example.test"
CATALOG = load_catalog()  # the real registry: every region, the big Nordic airports, Havana
SETTINGS = make_settings({"kiwi": {"base_url": URL}})
JSON = {"content-type": "application/json", "accept": "application/json, text/event-stream"}
HEADERS = {**JSON, "mcp-protocol-version": "2025-06-18"}
NORDIC = {"STO", "CPH", "HEL"}
AREAS = ({"EWR", "JFK"}, {"PHL"}, {"IAD", "BWI", "DCA"})
SUMMER = ("17/05/2027", "06/07/2027")
JUNE = ("10/06/2027", "11/06/2027")

Itinerary = dict[str, Any]


def source(profile: str = "mixed", *, now: datetime = NOW, seed: int = 7, **more: Any) -> httpx.MockTransport:
    return mock_transport(CATALOG, SETTINGS, now=now, seed=seed, profile=profile, **more)


def send(fake: httpx.MockTransport, message: Any, headers: Any = HEADERS, to: str = f"POST {URL}") -> httpx.Response:
    return fake.handle_request(httpx.Request(*to.split(), headers=headers, content=json.dumps(message)))


def call(arguments: Any, tool: str = "search-flight") -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}


def message_of(response: httpx.Response) -> dict[str, Any]:
    """The JSON-RPC message in the one event of an answer."""
    assert (response.status_code, response.headers["content-type"]) == (200, "text/event-stream")
    event, data, *end = response.text.split("\r\n")
    assert (event, data[:6], end) == ("event: message", "data: ", ["", ""])
    message: dict[str, Any] = json.loads(data[6:])
    assert (message["jsonrpc"], message["id"]) == ("2.0", 7)
    return message


def search(city: str, depart: tuple[str, str], nights: tuple[int, int], **more: Any) -> dict[str, Any]:
    """The arguments of a search for ordinary tickets from all home airports; None in `more` leaves one out."""
    arguments = {
        "flyFrom": "EWR,JFK,PHL,IAD,BWI,DCA", "flyTo": ",".join(CATALOG.city(city).airports),
        "departureDate": depart[0], "departureDateTo": depart[1],
        "nights_in_dst_from": nights[0], "nights_in_dst_to": nights[1],
        "adults": 1, "cabinClass": "M", "currency": "USD", "sort": "price",
        "allow_self_transfer": False, "allow_diff_airport_connection": False, **more,
    }
    return {name: value for name, value in arguments.items() if value is not None}


def found(arguments: Mapping[str, Any], now: datetime = NOW) -> list[Itinerary]:
    """The itineraries of an answer. One search in fifty fails; it is sent again in a run that starts a minute later."""
    for minute in range(9):
        response = send(source(now=now + timedelta(minutes=minute)), call(arguments))
        if response.status_code == 200 and not message_of(response)["result"]["isError"]:
            content = message_of(response)["result"]["structuredContent"]
            itineraries: list[Itinerary] = content["itineraries"]
            assert (content["error"], content["currency"], content["resultsCount"]) == (None, "USD", len(itineraries))
            return itineraries
    raise AssertionError(f"no answer to {arguments}")


def at(itinerary: Itinerary, side: str, event: str) -> datetime:
    """The local time of the `departure` or `arrival` of one direction."""
    return datetime.fromisoformat(itinerary[side][f"{event}Time"])


def nights(itinerary: Itinerary) -> int:
    return (at(itinerary, "inbound", "departure").date() - at(itinerary, "outbound", "arrival").date()).days


def slowest(itinerary: Itinerary) -> int:
    """The travel time of the slower direction in seconds."""
    return max(itinerary["outbound"]["durationSeconds"], itinerary["inbound"]["durationSeconds"])


def is_hidden_city(itinerary: Itinerary) -> bool:
    """The id names more flights than the itinerary shows."""
    shown = len(itinerary["outbound"]["segments"]) + len(itinerary["inbound"]["segments"])
    return len(itinerary["id"].split("|")) > shown


def day(text: str) -> date:
    return datetime.strptime(text, "%d/%m/%Y").date()


class Answer(NamedTuple):
    city: str
    arguments: dict[str, Any]
    number: int  # the id of the message
    body: str
    itineraries: list[Itinerary]


class Round(NamedTuple):
    result: IngestResult
    statuses: list[int]  # of all requests
    answers: list[Answer]  # of the searches that did not fail


def whole_round(data_dir: Path, profile: str, catalog: Catalog) -> Round:
    """A run with room for every search, so that it ends when all trips are checked."""
    room = {"base_url": URL, "max_requests_per_run": 10_000, "time_budget_seconds": 1_000_000}
    settings, clock = make_settings({"kiwi": room}), VirtualClock()
    fake = mock_transport(catalog, settings, now=NOW, profile=profile, clock=clock)
    cities = {",".join(city.airports): city.code for city in catalog.cities()}
    statuses, answers = list[int](), list[Answer]()

    def handler(request: httpx.Request) -> httpx.Response:
        message, response = json.loads(request.content), fake.handle_request(request)
        statuses.append(response.status_code)
        if message["method"] == "tools/call" and '"isError":false' in response.text:
            content = json.loads(response.text.split("data: ", 1)[1])["result"]["structuredContent"]
            asked = message["params"]["arguments"]
            answers.append(Answer(cities[asked["flyTo"]], asked, message["id"], response.text, content["itineraries"]))
        return response

    more: Any = {"transport": httpx.MockTransport(handler), "sleep": clock.sleep, "clock": clock}
    result = run_ingestion(settings, catalog, data_dir=data_dir, now=NOW, mode="mock", telemetry=None, **more)
    return Round(result, statuses, answers)


@pytest.fixture(scope="module")
def mixed(tmp_path_factory: pytest.TempPathFactory) -> Round:
    """All trips of the real registry with the profile `mixed`."""
    return whole_round(tmp_path_factory.mktemp("mixed"), "mixed", CATALOG)


BREAKS = {"spring-2027": ("2027-03-04", "2027-03-14"), "postgrad-2027": ("2027-05-17", "2027-07-16")}
BLACKOUTS = (("2027-05-01", "2027-05-07"), ("2027-05-13", "2027-05-16"))
MINUTES = {"long_weekend": (360, 405), "break_8": (600, 645), "break_11": (1440, 1440)}
AFTER_CLASS = {"IAD": 17, "BWI": 17, "DCA": 16}


def leaves_too_early(origin: str, day: str, hour: int) -> bool:
    """On the first day of a trip, always a Thursday in the term: before 5:00, and around Washington before one can be
    at the airport after class."""
    classes = "2027-01-11" <= day <= "2027-04-28" and not "2027-03-05" <= day <= "2027-03-14"
    return hour < (AFTER_CLASS.get(origin, 5) if classes else 5)


def fits(city: str, slot: str, offer: Offer) -> bool:
    """The rules of §5.2, written down a second time."""
    kind, _, break_id = slot.partition("@")
    out, back = offer.outbound, offer.inbound
    leaves, lands = datetime.fromisoformat(out.departs), datetime.fromisoformat(back.arrives)
    first, last = out.departs[:10], back.arrives[:10]
    days = (lands.date() - leaves.date()).days + 1
    too_early = leaves_too_early(out.origin, first, leaves.hour)
    if kind == "long_weekend":
        in_time = (leaves.weekday(), days, back.departs[:10]) == (3, 4, last) and not too_early
        in_time = in_time and all(last < start or first > end for start, end in BLACKOUTS)
    else:
        start, end = BREAKS[break_id]
        in_time = start <= first and last <= end and (first > start or not too_early)
        in_time = in_time and (8 <= days <= 10 if kind == "break_8" else 11 <= days <= 21)
    one_area = any({out.origin, back.dest} <= area for area in AREAS)
    one_city = {out.dest, back.origin} <= set(CATALOG.city(city).airports)
    return in_time and one_area and one_city and out.minutes <= MINUTES[kind][0] and back.minutes <= MINUTES[kind][1]


def test_a_complete_round_checks_every_trip_and_stores_only_offers_that_fit(mixed: Round) -> None:
    result, universe = mixed.result, trip_universe(CATALOG, make_ctx(NOW.date()))
    failed = {record.trip for record in result.lookups if record.outcome in ("invalid", "error")}
    assert (result.stop_reason, result.provider_status) == ("all_checked", "ok")
    assert result.checked == {trip.key for trip in universe} - failed
    assert result.offers is not None
    priced = 0
    for trip in universe:
        record = result.offers.record(trip)
        assert record is not None and record.failed is (trip.key in failed)
        for offer in record.offers:
            assert fits(trip.city, trip.slot.id, offer) and offer.link is None, (trip.key, offer)
        priced += bool(record.offers)
    assert priced == result.trips_priced > 250


def test_every_answer_can_be_read_and_tells_the_hidden_city_tickets_apart(mixed: Round) -> None:
    shown, hidden = Counter[bool](), Counter[bool]()
    for city, _, number, body, itineraries in mixed.answers:
        answer = parse_search(body, number)
        assert (answer.results, answer.skipped) == (len(itineraries), 0)
        assert answer.hidden_city == sum(map(is_hidden_city, itineraries))
        shown[city in NORDIC] += answer.results
        hidden[city in NORDIC] += answer.hidden_city
    assert 0.8 <= hidden[True] / shown[True] <= 0.97  # nine in ten at Stockholm, Copenhagen and Helsinki
    assert 0.01 <= hidden[False] / shown[False] <= 0.06  # now and then everywhere else
    assert NORDIC & {answer.city for answer in mixed.answers if "price_from" in answer.arguments}  # next pages


def test_a_list_holds_at_most_15_itineraries_the_cheapest_first_in_whole_dollars(mixed: Round) -> None:
    sizes = Counter(len(answer.itineraries) for answer in mixed.answers)
    assert max(sizes) == 15 and sizes[15] > 200
    for answer in mixed.answers:
        prices = [itinerary["price"] for itinerary in answer.itineraries]
        assert prices == sorted(prices) and all(price == int(price) >= 100 for price in prices)
        assert not any(itinerary["bookingUrl"] for itinerary in answer.itineraries)


def test_mixed_has_trips_that_do_not_fit_and_a_few_failed_searches(mixed: Round) -> None:
    ctx = make_ctx(NOW.date())
    trips = {trip.key: trip for trip in trip_universe(CATALOG, ctx)}
    lookups = [record for record in mixed.result.lookups if record.trip is not None]
    answered = [str(record.trip) for record in lookups if record.outcome in ("found", "empty")]
    lists = [
        ({misfit(trips[key], offer, ctx) for offer in parse_search(answer.body, answer.number).offers}, answer)
        for key, answer in zip(answered, mixed.answers, strict=True)
    ]
    assert set().union(*(reasons for reasons, _ in lists)) == {None, "airport", "dates", "time"}
    full = [reasons for reasons, answer in lists if len(answer.itineraries) == 15]
    assert sum(reasons != {None} for reasons in full) >= 0.95 * len(full)
    failed = Counter(record.outcome for record in lookups if record.outcome not in ("found", "empty"))
    assert set(failed) == {"invalid", "error"} and 0.005 <= failed.total() / len(lookups) <= 0.05
    assert not any(answer.itineraries for answer in mixed.answers if answer.city == "HAV")


def test_generous_has_a_price_for_every_trip_and_only_fast_nonstop_flights(tmp_path: Path) -> None:
    result, statuses, answers = whole_round(tmp_path, "generous", small_catalog())
    assert (result.stop_reason, result.trips_priced, set(statuses)) == ("all_checked", 17, {200, 202})
    assert {record.outcome for record in result.lookups if record.trip} <= {"found", "empty"}
    for itinerary in (itinerary for answer in answers for itinerary in answer.itineraries):
        assert not is_hidden_city(itinerary)
        for way in (itinerary["outbound"], itinerary["inbound"]):
            assert way["stops"] == 0 and abs(way["durationSeconds"] / 60 - fastest(way["from"], way["to"])) <= 5


def test_closed_answers_the_first_request_with_403_and_there_is_no_other_profile(tmp_path: Path) -> None:
    result, statuses, _ = whole_round(tmp_path, "closed", small_catalog())
    assert (statuses, result.stop_reason, result.provider_status) == ([403], "http_block", "blocked")
    with pytest.raises(ValueError, match="mixed, generous, closed"):
        source("open")


PLACES: dict[str, tuple[str, float, float]] = {  # time zone, latitude, longitude
    "MIA": ("America/New_York", 25.8, -80.3), "BOG": ("America/Bogota", 4.7, -74.1),
    "LAX": ("America/Los_Angeles", 33.9, -118.4), "HNL": ("Pacific/Honolulu", 21.3, -157.9),
    "DUB": ("Europe/Dublin", 53.4, -6.3), "LHR": ("Europe/London", 51.5, -0.5),
    "LIS": ("Europe/Lisbon", 38.8, -9.1), "CDG": ("Europe/Paris", 49.0, 2.5),
    "FRA": ("Europe/Berlin", 50.0, 8.6), "IST": ("Europe/Istanbul", 41.3, 28.7),
    "ADD": ("Africa/Addis_Ababa", 9.0, 38.8), "DOH": ("Asia/Qatar", 25.3, 51.6),
    "TPE": ("Asia/Taipei", 25.1, 121.2),
    **{code: (city.tz, city.lat, city.lon) for city in CATALOG.cities() for code in city.airports},
    **{home.iata: ("America/New_York", home.lat, home.lon) for home in CATALOG.origins},
}


def moments(local: str, airport: str) -> set[datetime]:
    """The moments a local time can mean: two when an autumn night repeats it, none when a spring night skips it."""
    wall, zone = datetime.fromisoformat(local), ZoneInfo(PLACES[airport][0])
    both = {wall.replace(tzinfo=zone, fold=fold).astimezone(UTC) for fold in (0, 1)}
    return {moment for moment in both if moment.astimezone(zone).replace(tzinfo=None) == wall}


def is_consistent(part: Mapping[str, Any]) -> bool:
    """Whether the two local times of a flight or a direction are as far apart as its duration says."""
    departs, arrives = moments(part["departureTime"], part["from"]), moments(part["arrivalTime"], part["to"])
    return any((end - start).total_seconds() == part["durationSeconds"] for start in departs for end in arrives)


def fastest(a: str, b: str) -> float:
    """Minutes at 900 km/h over the great circle, with 24 minutes to climb and to land."""
    (_, lat1, lon1), (_, lat2, lon2) = PLACES[a], PLACES[b]
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    return 6371 * math.acos(math.sin(p1) * math.sin(p2) + math.cos(p1) * math.cos(p2) * math.cos(dl)) / 15 + 24


def test_flights_have_real_times_durations_stops_and_airlines(mixed: Round) -> None:
    itineraries = {itinerary["id"]: itinerary for answer in mixed.answers for itinerary in answer.itineraries}
    stops, hours = Counter[int](), Counter[int]()
    for way in (itinerary[side] for itinerary in itineraries.values() for side in ("outbound", "inbound")):
        flights = way["segments"]
        assert (way["from"], way["to"], way["stops"]) == (flights[0]["from"], flights[-1]["to"], len(flights) - 1)
        assert is_consistent(way), way
        for part in flights:
            assert is_consistent(part), part
            assert -5 <= part["durationSeconds"] / 60 - fastest(part["from"], part["to"]) <= 45, part
            assert part["carrierName"] and part["flightNumber"][:2] == part["carrier"]
        for one, other in pairwise(flights):
            assert one["to"] == other["from"]
            wait = min(moments(other["departureTime"], other["from"])) - min(moments(one["arrivalTime"], one["to"]))
            assert timedelta(minutes=45) <= wait <= timedelta(hours=5)
        stops[way["stops"]] += 1
        hours[int(way["departureTime"][11:13])] += 1
    assert set(stops) == {0, 1, 2}
    assert min(hours) >= 5 and len(hours) >= 12


@pytest.mark.parametrize(("city", "way", "night"), [("LIM", "back", (3, 13)), ("CMN", "out", (3, 27))])
def test_no_flight_takes_off_in_the_hour_that_a_spring_night_leaves_out(city: str, way: Any, night: Any) -> None:
    place, takes_off = CATALOG.city(city), date(2027, *night)
    for seed in range(150):
        for home in CATALOG.origins:
            for leg in flight(place, CATALOG.nation(place.iso2).region, home, way, takes_off, seed, easy=False):
                assert moments(f"{leg.departs:%Y-%m-%dT%H:%M}", leg.origin), leg


RULES: dict[str, tuple[Any, Any]] = {  # argument: values to try, and which itineraries they let through
    "departureDate": (JUNE, lambda i, v: at(i, "outbound", "departure").date() >= day(v)),
    "departureDateTo": (JUNE, lambda i, v: at(i, "outbound", "departure").date() <= day(v)),
    "nights_in_dst_from": ((6, 7), lambda i, v: nights(i) >= v),
    "nights_in_dst_to": ((6, 7), lambda i, v: nights(i) <= v),
    "fly_days": ("0123456", lambda i, v: at(i, "outbound", "departure").isoweekday() % 7 == int(v)),
    "ret_fly_days": ("0123456", lambda i, v: at(i, "inbound", "departure").isoweekday() % 7 == int(v)),
    "dtime_from": (range(24), lambda i, v: at(i, "outbound", "departure").hour >= v),
    "ret_dtime_to": (range(24), lambda i, v: at(i, "inbound", "departure").hour <= v),
    "max_fly_duration": (range(1, 40), lambda i, v: slowest(i) <= v * 3600),
}


@pytest.mark.parametrize("city", ["TLL", "SAO", "MNL"])
def test_each_argument_lets_through_exactly_what_it_allows(city: str) -> None:
    base = search(city, JUNE, (6, 7), flyFrom="JFK,PHL,IAD")
    everything = found(base)
    assert 10 <= len(everything) < 15  # nothing is cut off, so a narrower search shows a part of this list
    assert {nights(itinerary) for itinerary in everything} == {6, 7}
    assert any(slowest(itinerary) % 3600 == 0 for itinerary in everything)  # exactly at a limit in hours
    prices = {int(itinerary["price"]) + step for itinerary in everything for step in (0, 1)}
    for name, (values, lets_through) in {**RULES, "price_from": (prices, lambda i, v: i["price"] >= v)}.items():
        sizes = set()
        for value in values:
            expected = [itinerary for itinerary in everything if lets_through(itinerary, value)]
            assert found(base | {name: value}) == expected, (name, value)
            sizes.add(len(expected))
        assert sizes - {0, len(everything)}, name  # some value made a difference
    for first, last in (("18/06/2027", "30/06/2027"), ("10/06/2027", "18/06/2027")):  # SkyWatch sends both or none
        expected = [i for i in everything if day(first) <= at(i, "inbound", "departure").date() <= day(last)]
        assert everything != found(base | {"returnDate": first, "returnDateTo": last}) == expected != []


@pytest.mark.parametrize("asked", ["PHL", "EWR,JFK", "JFK,DCA", "IAD,BWI,DCA", "KEF", "RKV", "RKV,KEF"])
def test_trips_use_only_the_airports_that_were_asked_for(asked: str) -> None:
    argument, out, back = ("flyTo", "to", "from") if asked[:3] in ("KEF", "RKV") else ("flyFrom", "from", "to")
    itineraries = found(search("REK", SUMMER, (7, 14), **{argument: asked}))
    used = {code for i in itineraries for code in (i["outbound"][out], i["inbound"][back])}
    assert len(itineraries) == 15 and used == set(asked.split(","))


def test_a_full_list_goes_on_with_its_highest_price() -> None:
    base = search("STO", SUMMER, (10, 20))
    pages = [found(base)]
    for _ in range(2):
        pages.append(found(base | {"price_from": int(pages[-1][-1]["price"])}))
    for page, following in pairwise(pages):
        repeated = [itinerary for itinerary in page if itinerary["price"] == page[-1]["price"]]
        assert following[: len(repeated)] == repeated and len(following) > len(repeated)


@pytest.mark.parametrize("flags", [(None, None), (True, True), (False, False), (False, None)], ids=str)
def test_the_self_transfer_cities_have_offers_unless_a_self_transfer_is_ruled_out(flags: Any) -> None:
    more = {"allow_self_transfer": flags[0], "allow_diff_airport_connection": flags[1]}
    for city in SETTINGS.kiwi.self_transfer:
        assert bool(found(search(city, SUMMER, (7, 20), **more))) is (flags[0] is not False), city
    assert found(search("REK", SUMMER, (7, 20), **more))  # any other city has offers either way


@pytest.mark.parametrize("change", [{"flyTo": "HAV"}, {"flyTo": "XXX"}, {"flyFrom": "BOS"}], ids=str)
def test_a_search_without_fares_gets_an_empty_list_and_no_error(change: dict[str, Any]) -> None:
    assert found(search("REK", SUMMER, (7, 14), **change)) == []


def test_dates_in_the_past_get_an_error_text_and_today_does_not() -> None:
    late = search("REK", ("19/01/2027", "28/01/2027"), (3, 3))
    content = message_of(send(source("generous"), call(late)))["result"]["structuredContent"]
    assert (content["currency"], content["resultsCount"], content["itineraries"]) == (None, 0, [])
    assert "in the past" in content["error"]
    assert found(late | {"departureDate": "20/01/2027"})


CHANGES: list[dict[str, Any]] = [
    {"max_stops": 1}, {"adults": "1"}, {"nights_in_dst_to": "14"}, {"nights_in_dst_to": 6}, {"price_from": 500.0},
    {"price_from": -1}, {"allow_self_transfer": "false"}, {"departureDate": "2027-05-17"},
    {"departureDate": "17/5/2027"}, {"departureDateTo": "31/06/2027"}, {"departureDateTo": "16/05/2027"},
    {"dtime_from": 24}, {"ret_dtime_to": -1}, {"fly_days": "7"}, {"ret_fly_days": 0}, {"cabinClass": "economy"},
    {"flyFrom": None}, {"flyTo": None}, {"departureDate": None},
]


@pytest.mark.parametrize("change", CHANGES, ids=str)
def test_an_argument_the_server_does_not_know_or_wants_in_another_form_is_refused(change: dict[str, Any]) -> None:
    response = send(source("generous"), call(search("REK", SUMMER, (7, 14), **change)))
    result = message_of(response)["result"]
    assert result["isError"] is True and "structuredContent" not in result
    with pytest.raises(WireError, match="the search failed: Input validation error"):
        parse_search(response.text, 7)


REFUSED: dict[str, dict[str, Any]] = {
    "GET": {"to": f"GET {URL}"},
    "another path": {"to": f"POST {URL}/other"},
    "content type": {"headers": {**HEADERS, "content-type": "text/plain"}},
    "no event stream": {"headers": {**HEADERS, "accept": "application/json"}},
    "protocol version": {"headers": {**HEADERS, "mcp-protocol-version": "2024-01-01"}},
    "no protocol version": {"headers": JSON},
    "no JSON-RPC": {"message": {"id": 7, "method": "tools/call"}},
}


@pytest.mark.parametrize("change", REFUSED.values(), ids=REFUSED)
def test_another_method_path_header_or_body_is_refused(change: dict[str, Any]) -> None:
    response = send(source("generous"), **{"message": call(search("REK", SUMMER, (7, 14))), **change})
    assert 400 <= response.status_code < 500 and "itineraries" not in response.text
    assert response.status_code not in (401, 403, 429)  # these would say that the server blocks the client


@pytest.mark.parametrize("message", [call({}, "feedback-to-devs"), {"jsonrpc": "2.0", "id": 7, "method": "tools/list"}])
def test_another_tool_or_rpc_method_gets_a_json_rpc_error(message: dict[str, Any]) -> None:
    answer = message_of(send(source("generous"), message))
    assert "result" not in answer and answer["error"]["code"] == -32601


def shape(value: Any, path: str = "") -> dict[str, set[str]]:
    """Every path of a JSON value with the types found there; the items of a list share one path."""
    types = {path: {type(value).__name__}}
    parts = [(f"{path}.{name}", part) for name, part in value.items()] if isinstance(value, dict) else []
    parts += [(f"{path}[]", part) for part in value] if isinstance(value, list) else []
    for below, part in parts:
        for deeper, names in shape(part, below).items():
            types.setdefault(deeper, set()).update(names)
    return types


def test_an_answer_has_the_names_and_types_of_the_saved_one() -> None:
    saved_file = Path(__file__).parent / "fixtures" / "kiwi" / "search_after_graduation.txt"
    saved = shape(json.loads(saved_file.read_bytes().split(b"data: ", 1)[1]))
    fake = shape(message_of(send(source(), call(search("REK", SUMMER, (7, 14))))))
    link = ".result.structuredContent.itineraries[].bookingUrl"
    assert (fake.pop(link), saved.pop(link)) == ({"NoneType"}, {"str"})
    assert {path: types for path, types in fake.items() if saved.get(path) != types} == {}
    unread = {"imageId", "fromCity", "fromCountry", "fromName", "toCity", "toCountry", "toName"}
    assert {path.rsplit(".", 1)[1] for path in saved.keys() - fake.keys()} <= unread


def test_a_session_opens_with_two_messages_and_has_no_id() -> None:
    opened = send(source(), {"jsonrpc": "2.0", "id": 7, "method": "initialize", "params": {}}, headers=JSON)
    assert message_of(opened)["result"]["protocolVersion"] == "2025-06-18"
    ready = send(source(), {"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert (ready.status_code, ready.text) == (202, "")
    assert "mcp-session-id" not in {*opened.headers, *ready.headers}


def digest(seed: int = 7, now: datetime = NOW) -> str:
    """The digest of the answers to some searches."""
    fake = source(seed=seed, now=now)
    asked = [search(city, SUMMER, (low, low + 6)) for city in ("REK", "LIM", "TYO", "STO") for low in (5, 10)]
    return hashlib.sha256(b"".join(send(fake, call(arguments)).content for arguments in asked)).hexdigest()


def test_equal_seeds_give_equal_bytes_in_every_process() -> None:
    code = "import tests.conftest; from tests.test_mock_api import digest; print(digest())"
    env = {**os.environ, "PYTHONHASHSEED": "1"}
    other = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, check=True)
    assert other.stdout.strip() == digest()
    assert len({digest(), digest(seed=8), digest(now=NOW + timedelta(days=40))}) == 3


def test_prices_hold_for_a_day_and_keep_a_level_for_months_with_a_sale_now_and_then() -> None:
    on_sale = 0
    for city in ("REK", "LIM", "TYO", "AKL"):
        asked = search(city, SUMMER, (10, 20))
        history = [found(asked, NOW + timedelta(days=number))[0]["price"] for number in range(90)]
        assert [found(asked, NOW.replace(hour=hour))[0]["price"] for hour in (0, 23)] == [history[0]] * 2
        usual = sorted(history)[45]
        assert sum(abs(price / usual - 1) <= 0.12 for price in history) >= 54
        on_sale += min(history) <= 0.8 * usual
    assert on_sale >= 2


def test_a_search_moves_the_clock_by_the_time_its_answer_takes() -> None:
    clock, took = VirtualClock(start=50.0), []
    fake = source("generous", clock=clock)
    for low in range(1, 13):
        before = clock()
        send(fake, call(search("REK", SUMMER, (low, low))))
        took.append(clock() - before)
    assert all(0.299 <= seconds <= 2.501 for seconds in took) and len(set(took)) > 6
    clock.sleep(1800)
    assert clock.elapsed == clock() - 50.0 == pytest.approx(1800 + sum(took))
