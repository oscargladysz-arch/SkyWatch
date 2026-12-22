"""The messages of the source (ARCHITECTURE.md §5.3). skywatch.ingest.wire.

The saved answers in tests/fixtures/kiwi are real. Built answers repeat their form and change one thing.
"""

from __future__ import annotations

import copy
import json
import random
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from skywatch.ingest import wire
from skywatch.ingest.plan import SearchWindow
from skywatch.ingest.wire import SearchAnswer, WireError, parse_result, parse_search
from skywatch.models import Bags, Flight, Offer

FIXTURES = Path(__file__).parent / "fixtures" / "kiwi"
D = date.fromisoformat


def exact(value: Any) -> str:
    """JSON text with sorted keys, which tells 1 from true and from 1.0. A comparison with == does not."""
    return json.dumps(value, sort_keys=True)


# ---- requests ------------------------------------------------------------------------------------------


def test_the_first_message_opens_a_session() -> None:
    client = {"name": "skywatch", "version": "1.0"}
    params = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": client}
    message = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": params}
    assert exact(json.loads(wire.initialize_body(1))) == exact(message)


def test_the_second_message_is_a_notification_so_it_has_no_id() -> None:
    assert json.loads(wire.initialized_body()) == {"jsonrpc": "2.0", "method": "notifications/initialized"}


def test_a_search_is_a_call_of_search_flight() -> None:
    arguments = {"flyFrom": "JFK", "adults": 1, "allow_self_transfer": False}
    params = {"name": "search-flight", "arguments": arguments}
    message = {"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": params}
    assert exact(json.loads(wire.search_body(12, arguments))) == exact(message)


HOME = ("EWR", "JFK", "PHL", "IAD", "BWI", "DCA")
COMMON = {"adults": 1, "cabinClass": "M", "currency": "USD", "sort": "price"}
ONE_TICKET = {"allow_self_transfer": False, "allow_diff_airport_connection": False}
# The first four values are the days of the flight out and of the flight home, then the nights.
WEEKENDS = SearchWindow(D("2026-12-24"), D("2027-03-18"), None, None, 2, 3)
SPRING = SearchWindow(D("2027-03-04"), D("2027-03-04"), D("2027-03-14"), D("2027-03-14"), 1, 10)
SUMMER = SearchWindow(D("2027-05-17"), D("2027-07-06"), D("2027-05-26"), D("2027-07-16"), 10, 20)


def test_the_arguments_for_long_weekends_in_reykjavik() -> None:
    window = replace(WEEKENDS, depart_weekday=3, return_weekday=6, depart_hour_from=5, max_hours=7)
    expected = {
        **{"flyFrom": "EWR,JFK,PHL,IAD,BWI,DCA", "flyTo": "KEF,RKV"},
        **{"departureDate": "24/12/2026", "departureDateTo": "18/03/2027"},
        **{"nights_in_dst_from": 2, "nights_in_dst_to": 3, "max_fly_duration": 7},
        **{"fly_days": "4", "ret_fly_days": "0", "dtime_from": 5},
    }
    arguments = wire.search_arguments(HOME, ("KEF", "RKV"), window, self_transfer=False)
    assert exact(arguments) == exact({**expected, **COMMON, **ONE_TICKET})


def test_the_arguments_for_spring_break_in_nice_with_a_latest_hour_of_the_flight_home() -> None:
    window = replace(SPRING, depart_hour_from=5, return_hour_to=18)
    expected = {
        **{"flyFrom": "EWR,JFK,PHL,IAD,BWI,DCA", "flyTo": "NCE"},
        **{"departureDate": "04/03/2027", "departureDateTo": "04/03/2027"},
        **{"returnDate": "14/03/2027", "returnDateTo": "14/03/2027"},
        **{"nights_in_dst_from": 1, "nights_in_dst_to": 10, "dtime_from": 5, "ret_dtime_to": 18},
    }
    arguments = wire.search_arguments(HOME, ("NCE",), window, self_transfer=False)
    assert exact(arguments) == exact({**expected, **COMMON, **ONE_TICKET})


def test_the_arguments_after_graduation_for_a_further_page_and_a_city_with_self_transfer() -> None:
    # The source allows a self-transfer and a change of airport unless the request says otherwise.
    expected = {
        **{"flyFrom": "IAD,BWI,DCA", "flyTo": "FUN", "price_from": 2006},
        **{"departureDate": "17/05/2027", "departureDateTo": "06/07/2027"},
        **{"returnDate": "26/05/2027", "returnDateTo": "16/07/2027"},
        **{"nights_in_dst_from": 10, "nights_in_dst_to": 20},
    }
    window = replace(SUMMER, price_from=2006)
    arguments = wire.search_arguments(("IAD", "BWI", "DCA"), ("FUN",), window, self_transfer=True)
    assert exact(arguments) == exact({**expected, **COMMON})


@pytest.mark.parametrize(
    ("out_from", "home_to", "sent"),
    [(0, 0, {"ret_dtime_to": 0}), (1, 23, {"dtime_from": 1, "ret_dtime_to": 23}), (0, None, {})],
)
def test_hour_0_is_a_limit_for_the_flight_home_and_none_for_the_flight_out(
    out_from: int, home_to: int | None, sent: dict[str, int]
) -> None:
    window = replace(SUMMER, depart_hour_from=out_from, return_hour_to=home_to)
    arguments = wire.search_arguments(HOME, ("DEL",), window, self_transfer=False)
    assert exact({name: value for name, value in arguments.items() if "dtime" in name}) == exact(sent)


@pytest.mark.parametrize(
    ("day", "text"),  # 2027-06-07 is a Monday; the source counts from Sunday = 0
    [("07", "1"), ("08", "2"), ("09", "3"), ("10", "4"), ("11", "5"), ("12", "6"), ("13", "0")],
)
def test_weekdays_are_texts_counted_from_sunday(day: str, text: str) -> None:
    weekday = D(f"2027-06-{day}").weekday()
    window = replace(SUMMER, depart_weekday=weekday, return_weekday=weekday)
    arguments = wire.search_arguments(HOME, ("KEF",), window, self_transfer=False)
    assert (arguments["fly_days"], arguments["ret_fly_days"]) == (text, text)


# ---- the body of an answer -------------------------------------------------------------------------------

ANSWER = '{"jsonrpc":"2.0","id":10,"result":{"n":1}}'
OTHER = '{"jsonrpc":"2.0","id":9,"result":{"n":0}}'
NOTE = '{"jsonrpc":"2.0","method":"notifications/message","params":{"data":"searching"}}'

FOUND = {
    "CRLF": f"event: message\r\ndata: {ANSWER}\r\n\r\n",
    "LF": f"event: message\ndata: {ANSWER}\n\n",
    "CR": f"event: message\rdata: {ANSWER}\r\r",
    "mixed line ends": f"data: {NOTE}\r\n\ndata: {ANSWER}\r\r\n",
    "no blank after the colon": f"data:{ANSWER}\n\n",
    "no blank line at the end": f"data: {ANSWER}",
    "several data lines": 'data: {"jsonrpc":"2.0",\ndata: "id":10,\ndata:"result":{"n":1}}\n\n',
    "comments and other fields": f": ping\n\nid: 7\nretry: 9\n: data: {OTHER}\ndata: {ANSWER}\n: end\n\n",
    "after a notification": f"data: {NOTE}\n\ndata: {ANSWER}\n\n",
    "after an answer to another request": f"data: {OTHER}\n\ndata: {ANSWER}\n\n",
    "after events that are no messages": f"data: ping\n\ndata:\n\ndata: [1]\n\ndata: {ANSWER}\n\n",
    "before an event that breaks off": f"data: {ANSWER}\n\ndata: {OTHER[:20]}",
    "JSON": ANSWER,
    "JSON between blanks": f"\r\n {ANSWER}\n",
}
NOT_FOUND = {
    "empty": "",
    "blank": " \r\n\r\n",
    "another id": f"data: {OTHER}\n\n",
    "no id": f"data: {NOTE}\n\n",
    "id null": '{"jsonrpc":"2.0","id":null,"result":{}}',
    "id as a text": '{"jsonrpc":"2.0","id":"10","result":{}}',
    "event that breaks off": f"event: message\r\ndata: {ANSWER[:-2]}",
    "JSON that breaks off": ANSWER[:-1],
    "two messages in one event": f"data: {{}}\ndata: {ANSWER}\n\n",
    "number split by the line end between two data lines": 'data: {"jsonrpc":"2.0","id":1\ndata: 0,"result":{}}\n\n',
    "text": "upstream error",
    "event with a text": "event: message\r\ndata: upstream error\r\n\r\n",
    "JSON values that are no messages": "data: null\n\ndata: 10\n\n",
    "nested too deep": "[" * 200_000,
    "neither result nor error": '{"jsonrpc":"2.0","id":10}',
    "result is a list": '{"jsonrpc":"2.0","id":10,"result":[]}',
    "result null": '{"jsonrpc":"2.0","id":10,"result":null}',
}


@pytest.mark.parametrize("name", FOUND)
def test_the_answer_with_the_right_id_is_found(name: str) -> None:
    assert parse_result(FOUND[name], 10) == {"n": 1}


@pytest.mark.parametrize("name", NOT_FOUND)
def test_a_body_without_an_answer_is_a_wire_error(name: str) -> None:
    for parse_body in (parse_result, parse_search):
        with pytest.raises(WireError):
            parse_body(NOT_FOUND[name], 10)


@pytest.mark.parametrize("frame", ["{}", "data: {}\r\n\r\n"], ids=["JSON", "event stream"])
def test_only_cr_and_lf_end_a_line(frame: str) -> None:
    words = "a\u2028b\u2029c\x85d"  # each of them ends a line for str.splitlines
    body = frame.replace("{}", f'{{"jsonrpc":"2.0","id":10,"result":{{"text":"{words}"}}}}')
    assert parse_result(body, 10) == {"text": words}


@pytest.mark.parametrize(
    ("text", "page"),
    [("<!DOCTYPE html><title>Just a moment...</title>", True), ("\r\n\t <html>", True), ("", False), ("  ", False)]
    + [(f"event: message\r\ndata: {ANSWER}\r\n\r\n", False), ('{"text":"<html>"}', False)],
)
def test_a_page_begins_with_an_angle_bracket(text: str, page: bool) -> None:
    assert wire.is_page(text) is page


# ---- the saved answers -----------------------------------------------------------------------------------


def saved(name: str) -> str:
    return (FIXTURES / name).read_bytes().decode("utf-8")  # read_text would lose the CRLF


def saved_message(name: str) -> dict[str, Any]:
    [line] = [line for line in saved(name).split("\r\n") if line.startswith("data: ")]
    message: dict[str, Any] = json.loads(line[6:])
    return message


def fly(ends: str, departs: str, arrives: str, minutes: int, airline: str, *stops: str) -> Flight:
    origin, dest = ends.split("-")
    return Flight(origin, dest, departs, arrives, minutes, stops, (airline,))


def link(number: int) -> str:
    return f"https://kiwi.com/u/test{number:06d}"


FI, GF, AI, KE = "Icelandair", "Gulf Air Bahrain", "Air India Limited", "Korean Air"
CABIN, CHECKED = Bags(personal_item=1, cabin_bag=1, checked_bag=0), Bags(personal_item=1, cabin_bag=1, checked_bag=1)
JFK_KEF = fly("JFK-KEF", "2027-04-08T23:10", "2027-04-09T08:55", 345, FI)
BWI_KEF = fly("BWI-KEF", "2027-01-21T19:40", "2027-01-22T06:30", 350, FI)
EWR_KEF = fly("EWR-KEF", "2027-02-04T19:35", "2027-02-05T06:15", 340, FI)
BY_BAHRAIN = fly("JFK-DEL", "2027-05-25T15:00", "2027-05-26T20:55", 1225, GF, "BAH")
JFK_DEL = fly("JFK-DEL", "2027-06-01T11:55", "2027-06-02T13:15", 950, AI)
BY_MUMBAI = fly("JFK-HND", "2027-03-04T10:05", "2027-03-06T04:55", 1730, AI, "BOM")
REYKJAVIK = (
    Offer(460, JFK_KEF, fly("KEF-JFK", "2027-04-11T19:50", "2027-04-11T22:05", 375, FI), CABIN, link(1)),
    Offer(460, JFK_KEF, fly("KEF-JFK", "2027-04-11T17:00", "2027-04-11T19:20", 380, FI), CABIN, link(2)),
    Offer(516, BWI_KEF, fly("KEF-BWI", "2027-01-24T17:00", "2027-01-24T18:40", 400, FI), CABIN, link(3)),
    Offer(918, EWR_KEF, fly("KEF-BWI", "2027-02-07T17:00", "2027-02-07T18:40", 400, FI), CABIN, link(4)),
)
DELHI = (
    Offer(798, BY_BAHRAIN, fly("DEL-JFK", "2027-06-07T21:50", "2027-06-08T10:00", 1300, GF, "BAH"), CHECKED, link(9)),
    Offer(942, JFK_DEL, fly("DEL-JFK", "2027-06-17T02:20", "2027-06-17T09:40", 1010, AI), CHECKED, link(10)),
    Offer(946, JFK_DEL, fly("DEL-JFK", "2027-06-11T02:20", "2027-06-11T09:40", 1010, AI), CHECKED, link(11)),
)
# The answer holds a fourth itinerary: $1,254 with All Nippon Airways, three flights, and an id that names four.
TOKYO = (
    Offer(1095, BY_MUMBAI, fly("NRT-JFK", "2027-03-14T14:00", "2027-03-14T20:40", 1180, KE, "ICN"), CHECKED, link(5)),
    Offer(1095, BY_MUMBAI, fly("NRT-JFK", "2027-03-14T20:40", "2027-03-15T10:00", 1580, KE, "ICN"), CHECKED, link(6)),
    Offer(1104, BY_MUMBAI, fly("NRT-JFK", "2027-03-14T17:10", "2027-03-14T22:00", 1070, KE, "ICN"), CHECKED, link(7)),
)


@pytest.mark.parametrize(
    ("name", "request_id", "expected"),
    [
        ("search_long_weekend.txt", 10, SearchAnswer(REYKJAVIK, results=4, skipped=0, hidden_city=0)),
        ("search_after_graduation.txt", 7, SearchAnswer(DELHI, results=3, skipped=0, hidden_city=0)),
        ("search_hidden_city.txt", 9, SearchAnswer(TOKYO, results=4, skipped=0, hidden_city=1)),
        ("search_empty.txt", 30, SearchAnswer((), results=0, skipped=0, hidden_city=0)),
    ],
)
def test_each_saved_answer_holds_these_offers(name: str, request_id: int, expected: SearchAnswer) -> None:
    assert parse_search(saved(name), request_id) == expected


def test_the_saved_answer_for_dates_in_the_past_reports_its_error_text() -> None:
    with pytest.raises(WireError, match="These dates are in the past"):
        parse_search(saved("search_past.txt"), 29)


def test_the_saved_answer_to_initialize_names_the_protocol_version() -> None:
    assert wire.protocol_version(parse_result(saved("initialize.txt"), 1)) == "2025-06-18"


@pytest.mark.parametrize("result", [{}, {"protocolVersion": None}, {"protocolVersion": ""}, {"protocolVersion": 2}])
def test_an_answer_to_initialize_without_a_version_is_a_wire_error(result: dict[str, Any]) -> None:
    with pytest.raises(WireError):
        wire.protocol_version(result)


# ---- failures the source reports, and answers without a readable list --------------------------------------

ITINERARY = saved_message("search_after_graduation.txt")["result"]["structuredContent"]["itineraries"][0]
OFFER = DELHI[0]
REMOVED = "<removed>"


def changed(value: Any, path: str, new: Any) -> Any:
    """A copy of `value` with another value at `path`, such as 'outbound.segments.0.from', or without it."""
    result = copy.deepcopy(value)
    node = result
    *parents, last = [int(part) if part.isdigit() else part for part in path.split(".")]
    for part in parents:
        node = node[part]
    if new is REMOVED:
        del node[last]
    else:
        node[last] = new
    return result


def body(message: dict[str, Any]) -> str:
    return json.dumps({"jsonrpc": "2.0", "id": 10, **message})


def search_message(itineraries: Any, **content: Any) -> dict[str, Any]:
    content = {"currency": "USD", "resultsCount": 15, "error": None, "itineraries": itineraries, **content}
    return {"result": {"isError": False, "structuredContent": content}}


def parse(itineraries: Any, **content: Any) -> SearchAnswer:
    return parse_search(body(search_message(itineraries, **content)), 10)


LONG_TEXT = "ask https://mcp.kiwi.com/help?token=abc for help " * 20


@pytest.mark.parametrize(
    "message",
    [
        {"error": {"code": -32602, "message": LONG_TEXT}},
        {"result": {"isError": True, "content": [{"type": "text", "text": LONG_TEXT}]}},
        {"result": {"isError": False, "structuredContent": {"error": LONG_TEXT}}},
        search_message([ITINERARY], currency=LONG_TEXT),
        search_message([{"tripType": LONG_TEXT}]),
    ],
    ids=["JSON-RPC error", "isError", "error text", "currency", "itinerary"],
)
def test_a_wire_error_repeats_the_words_of_the_source_in_at_most_200_characters_without_a_url(
    message: dict[str, Any],
) -> None:
    with pytest.raises(WireError, match="ask for help") as caught:
        parse_search(body(message), 10)
    text = str(caught.value)
    assert len(text) <= 200
    assert "://" not in text and "kiwi" not in text and "token" not in text


@pytest.mark.parametrize("content", [REMOVED, None, True, 5, 1.5, "text", {}, [], [5], [None], [{"type": "image"}]])
def test_a_failed_call_is_a_wire_error_whatever_its_content_is(content: Any) -> None:
    message = search_message([ITINERARY])
    message["result"] |= {"isError": True} if content is REMOVED else {"isError": True, "content": content}
    with pytest.raises(WireError):
        parse_search(body(message), 10)


@pytest.mark.parametrize("path", ["result.structuredContent", "result.structuredContent.itineraries"])
@pytest.mark.parametrize("value", [REMOVED, None, {}, "none", 0])
def test_an_answer_without_a_list_of_itineraries_is_a_wire_error(path: str, value: Any) -> None:
    with pytest.raises(WireError):
        parse_search(body(changed(search_message([]), path, value)), 10)


def test_an_empty_error_text_is_an_error_too() -> None:
    with pytest.raises(WireError):
        parse([ITINERARY], error="")


@pytest.mark.parametrize("currency", ["EUR", "usd", None])
def test_another_currency_is_a_wire_error_unless_there_are_no_results(currency: str | None) -> None:
    with pytest.raises(WireError):
        parse([ITINERARY], currency=currency)
    assert parse([], currency=currency) == SearchAnswer((), results=0, skipped=0, hidden_city=0)


def test_a_list_in_which_nothing_can_be_read_is_a_wire_error() -> None:
    oneway = changed(ITINERARY, "tripType", "oneway")
    with pytest.raises(WireError):
        parse([oneway, None, {}])
    assert parse([oneway, None, ITINERARY, {}]) == SearchAnswer((OFFER,), results=4, skipped=3, hidden_city=0)


# ---- every field of an itinerary -------------------------------------------------------------------------

WAYS = ("outbound", "inbound")
JUNK = [REMOVED, None, True, -1, "", "x", [], [None], {}, {"x": 1}]  # wrong in every field that counts
# Without a right value in one of these the itinerary is skipped.
NEEDED = {"tripType", "price", *WAYS} | {
    f"{way}.{field}"
    for way in WAYS
    for field in (
        *("durationSeconds", "segments", "segments.0", "segments.1"),
        *("segments.0.from", "segments.0.to", "segments.0.departureTime"),
        *("segments.1.from", "segments.1.to", "segments.1.arrivalTime"),
    )
}
BAGS = {"baggage", "baggage.personalItem", "baggage.cabinBag", "baggage.checkedBag"}
AIRLINES = {f"{way}.segments.{number}.carrierName" for way in WAYS for number in (0, 1)}
# These are not read: the ends and the times of a direction are those of its segments.
SEGMENT = ("fromCity", "toCity", "fromName", "toName", "fromCountry", "toCountry", "durationSeconds", "flightNumber")
UNREAD = {"priceFormatted", "totalDurationSeconds", "imageId"} | {
    f"{way}.{field}"
    for way in WAYS
    for field in (
        *("from", "to", "departureTime", "arrivalTime", "stops", "cabinClass"),
        *("route", "route.0", "route.1", "route.2", "segments.0.arrivalTime", "segments.1.departureTime"),
        *(f"segments.{number}.{name}" for number in (0, 1) for name in (*SEGMENT, "carrier", "cabinClass")),
    )
}


def paths(value: Any, prefix: str = "") -> Iterator[str]:
    """The path of every member of a JSON value, however deep."""
    items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, member in items:
        yield f"{prefix}{key}"
        yield from paths(member, f"{prefix}{key}.")


def with_junk(fields: set[str]) -> Iterator[tuple[str, Offer | None]]:
    """(the change, the offer of the changed itinerary or None when it was skipped), for all junk in all fields."""
    for path in sorted(fields):
        for junk in JUNK:
            if junk is REMOVED and path[-1].isdigit():
                continue  # one segment less is another itinerary, not a broken one
            answer = parse([ITINERARY, changed(ITINERARY, path, junk)])
            assert (answer.results, answer.hidden_city, answer.offers[0]) == (2, 0, OFFER)
            assert answer.skipped + len(answer.offers) == 2
            yield f"{path} = {junk!r}", None if answer.skipped else answer.offers[1]


def test_the_tables_name_every_field_of_an_itinerary_once() -> None:
    tables = (NEEDED, BAGS, AIRLINES, UNREAD, {"id", "bookingUrl"})
    assert sorted(paths(ITINERARY)) == sorted(path for table in tables for path in table)


def test_an_itinerary_with_junk_in_a_needed_field_is_skipped() -> None:
    assert [what for what, offer in with_junk(NEEDED) if offer is not None] == []


def test_junk_in_a_field_that_is_not_read_changes_nothing() -> None:
    assert [what for what, offer in with_junk(UNREAD | {"id"}) if offer != OFFER] == []


def test_without_readable_bags_or_a_readable_link_the_itinerary_is_kept_without_them() -> None:
    assert [what for what, offer in with_junk(BAGS) if offer != replace(OFFER, bags=None)] == []
    assert [what for what, offer in with_junk({"bookingUrl"}) if offer != replace(OFFER, link=None)] == []


@pytest.mark.parametrize(
    ("path", "values"),
    [
        ("tripType", ["oneway", "Return", ["return"]]),
        ("price", ["798", 0, 0.49, float("nan"), float("inf"), float("-inf"), 10**400]),
        ("outbound.durationSeconds", ["73500", 0, float("nan"), float("inf"), 10**400]),
        ("inbound.segments.0.from", ["DELH", "DE", "del", "D L", 101]),
        ("inbound.segments.0.to", ["BAHR", "bah"]),
        ("outbound.segments.0.departureTime", ["2027-02-29T15:00:00", "2027-05-25T24:30:00", "2027-05-25"]),
        ("outbound.segments.0.departureTime", ["2027-05-25 15:00:00", "25/05/2027T15:00", 1811257200]),
        ("outbound.segments.0.departureTime", ["2027-05-25T15:00:00Z", "2027-05-25T15:00:00-04:00"]),
        ("inbound.segments.1.arrivalTime", ["2027-05-24T23:59:00"]),  # back on the day before it left
    ],
)
def test_an_itinerary_with_an_impossible_value_is_skipped(path: str, values: list[Any]) -> None:
    for value in values:
        answer = parse([changed(ITINERARY, path, value), ITINERARY])
        assert answer == SearchAnswer((OFFER,), results=2, skipped=1, hidden_city=0), value


@pytest.mark.parametrize(
    ("counts", "bags"),
    [((1, 0, 2), Bags(1, 0, 2)), ((0, 0, 0), Bags(0, 0, 0)), ((1, 1, 0.5), None), ((1, 1, "1"), None)],
)
def test_bags_count_when_all_three_are_whole_numbers(counts: tuple[Any, ...], bags: Bags | None) -> None:
    baggage = dict(zip(("personalItem", "cabinBag", "checkedBag"), counts))
    assert parse([changed(ITINERARY, "baggage", baggage)]).offers == (replace(OFFER, bags=bags),)


@pytest.mark.parametrize(
    ("url", "kept"),
    [
        ("https://kiwi.com/u/88z242k2nd", True),
        ("https://www.kiwi.com/en/booking?token=x", True),
        ("http://kiwi.com/u/88z242k2nd", False),
        ("https://kiwi.com.example.test/u/1", False),
        ("https://example.test/https://kiwi.com/u/1", False),
        ("https://kiwi.com/u/1 2", False),
    ],
)
def test_only_a_page_of_kiwi_com_is_a_booking_link(url: str, kept: bool) -> None:
    assert parse([changed(ITINERARY, "bookingUrl", url)]).offers == (replace(OFFER, link=url if kept else None),)


# ---- what the values become ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("price", "usd"), [(460, 460), (460.0, 460), (460.49, 460), (460.5, 461), (461.5, 462), (0.5, 1), (12345.0, 12345)]
)
def test_prices_are_rounded_half_up(price: float, usd: int) -> None:
    [offer] = parse([changed(ITINERARY, "price", price)]).offers
    assert exact(offer.price_usd) == exact(usd)


@pytest.mark.parametrize(
    ("seconds", "minutes"), [(20699, 345), (20700, 345), (20701, 346), (20760, 346), (20761, 347), (1, 1), (60.5, 2)]
)
def test_travel_times_are_rounded_up(seconds: float, minutes: int) -> None:
    [offer] = parse([changed(ITINERARY, "inbound.durationSeconds", seconds)]).offers
    assert exact(offer.inbound.minutes) == exact(minutes)


def test_stops_and_airlines_come_in_the_order_flown_with_a_change_of_airport_and_each_airline_once() -> None:
    names = ("Virgin  Atlantic ", "British Airways", "Virgin Atlantic")
    ends = (("JFK", "LGW"), ("LHR", "BAH"), ("BAH", "DEL"))
    times = {"departureTime": "2027-05-25T15:00:00", "arrivalTime": "2027-05-26T20:55:00"}
    segments = [{"from": a, "to": b, "carrierName": name, **times} for (a, b), name in zip(ends, names)]
    [offer] = parse([changed(ITINERARY, "outbound.segments", segments)]).offers
    airlines = ("Virgin Atlantic", "British Airways")
    assert offer.outbound == replace(BY_BAHRAIN, stops=("LGW/LHR", "BAH"), airlines=airlines)


@pytest.mark.parametrize("name", [REMOVED, None, "", " ", 7])
@pytest.mark.parametrize(("carrier", "airlines"), [("GF", ("GF", GF)), ("", (GF,)), (None, (GF,)), (REMOVED, (GF,))])
def test_an_airline_without_name_shows_its_code_or_nothing(name: Any, carrier: Any, airlines: tuple[str, ...]) -> None:
    itinerary = changed(ITINERARY, "outbound.segments.0.carrierName", name)
    [offer] = parse([changed(itinerary, "outbound.segments.0.carrier", carrier)]).offers
    assert offer == replace(OFFER, outbound=replace(BY_BAHRAIN, airlines=airlines))


@pytest.mark.parametrize(
    ("name", "counts"),
    [
        ("Air Canada", True),
        ("Sun Country Airlines (MN)", True),
        ("Volaris Costa Rica S.A.", True),
        ("GOL Linhas Aereas S/A", True),
        ("A" * 60, True),
        ("A" * 61, False),
        ("https://evil.example/login", False),
        ("www.evil-airline.com", False),
        ("evil-airline.com", False),
        ("evil-airline/login", False),
        ("Log in at evil/a", False),
        ("Log in at x/login", False),
        ("me@evil-airline", False),
        ("Gulf\u202eAir", False),  # turns the direction of the text around
    ],
)
def test_a_name_that_is_too_long_or_holds_a_web_address_gives_way_to_the_code(name: str, counts: bool) -> None:
    itinerary = changed(ITINERARY, "outbound.segments.0.carrierName", name)
    [offer] = parse([changed(itinerary, "outbound.segments.0.carrier", "XX")]).offers
    assert offer.outbound.airlines == (name if counts else "XX", GF)
    [offer] = parse([changed(itinerary, "outbound.segments.0.carrier", name)]).offers
    assert offer.outbound.airlines == ((name, GF) if counts else (GF,))


def test_a_flight_can_land_before_it_takes_off_and_a_trip_can_end_on_the_day_it_starts() -> None:
    [offer] = parse([changed(ITINERARY, "inbound.segments.0.departureTime", "2027-06-08T17:30:00")]).offers
    assert (offer.inbound.departs, offer.inbound.arrives) == ("2027-06-08T17:30", "2027-06-08T10:00")  # date line
    [offer] = parse([changed(ITINERARY, "inbound.segments.1.arrivalTime", "2027-05-25T23:59:00")]).offers
    assert (offer.depart_date, offer.return_date) == ("2027-05-25", "2027-05-25")


# ---- hidden-city tickets and the next page ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("ident", "hidden"),
    [("a|b|c", 0), ("a|b", 0), ("a", 0), ("", 0), ("a|b|c|d", 1), ("a|b|c|d|e", 1), (REMOVED, 0), (None, 0)],
)
def test_an_id_with_more_parts_than_flights_is_a_hidden_city_ticket(ident: Any, hidden: int) -> None:
    home = {**ITINERARY["inbound"]["segments"][0], "to": "JFK", "arrivalTime": "2027-06-08T10:00:00"}
    itinerary = changed(ITINERARY, "inbound.segments", [home])  # two flights out and one back
    offer = replace(OFFER, inbound=replace(OFFER.inbound, stops=()))
    answer = parse([changed(itinerary, "id", ident)])
    assert answer == SearchAnswer((offer,) * (1 - hidden), results=1, skipped=0, hidden_city=hidden)


def listed(prices: list[int], *, hidden: Sequence[int], broken: Sequence[int]) -> SearchAnswer:
    """The answer with an itinerary for each price; `hidden` and `broken` are places in the list."""
    itineraries = [{**ITINERARY, "price": price} for price in prices]
    for place in hidden:
        itineraries[place]["id"] = "a|b|c|d|e"
    for place in broken:
        itineraries[place]["tripType"] = "oneway"
    return parse(itineraries)


RISING = list(range(601, 616))  # 15 prices, 601 to 615


@pytest.mark.parametrize(
    ("prices", "hidden", "broken", "next_price"),
    [
        pytest.param(RISING, (), (), 615, id="15 itineraries"),
        pytest.param(RISING[:14], (), (), None, id="14 itineraries"),
        pytest.param([*RISING, 700], (), (), 700, id="16 itineraries"),
        pytest.param([], (), (), None, id="none"),
        pytest.param([653] * 15, (), (), 654, id="equal prices"),
        pytest.param([653] * 14, (), (), None, id="equal prices in a short list"),
        pytest.param([652, *[653] * 14], (), (), 653, id="all but one equal"),
        pytest.param([615, *RISING[:14]], (), (), 615, id="the highest price first"),
        pytest.param(RISING, (13, 14), (), 615, id="hidden-city tickets at the end"),
        pytest.param(RISING, range(15), (), 615, id="hidden-city tickets alone"),
        pytest.param(RISING, (), (13, 14), 613, id="skipped at the end"),
        pytest.param([*[653] * 14, 900], (), (14,), 654, id="equal prices but for a skipped one"),
    ],
)
def test_where_a_full_list_goes_on(
    prices: list[int], hidden: Sequence[int], broken: Sequence[int], next_price: int | None
) -> None:
    assert listed(prices, hidden=hidden, broken=broken).next_price == next_price


def test_random_lists_against_a_plain_count() -> None:
    rng = random.Random(15)
    for _ in range(300):
        kinds = rng.choices(("fits", "hidden", "broken"), weights=(6, 3, 2), k=rng.randint(12, 18))
        prices = [500 + rng.randint(0, rng.choice((0, 40))) for _ in kinds]
        hidden, broken = ([i for i, kind in enumerate(kinds) if kind == name] for name in ("hidden", "broken"))
        answer = listed(prices, hidden=hidden, broken=broken)
        read = [price for price, kind in zip(prices, kinds) if kind != "broken"]
        assert [offer.price_usd for offer in answer.offers] == [p for p, kind in zip(prices, kinds) if kind == "fits"]
        assert (answer.results, answer.hidden_city, answer.skipped) == (len(kinds), len(hidden), len(broken))
        further = max(read) + (len(set(read)) == 1)
        assert answer.next_price == (further if len(kinds) >= 15 else None)


@pytest.mark.parametrize("failed", [False, True], ids=["an answer", "a reported failure"])
def test_damage_anywhere_ends_in_a_counted_answer_or_in_a_wire_error(failed: bool) -> None:
    message = saved_message("search_hidden_city.txt")
    message["result"]["isError"] = failed
    content = message["result"]["structuredContent"]
    content["itineraries"] = content["itineraries"][2:]
    for path in paths(message):
        for junk in (*JUNK, 5, 1.5, 10**400, float("nan"), "\ud800"):
            try:
                answer = parse_search(json.dumps(changed(message, path, junk)), 9)
            except WireError as error:
                assert 0 < len(str(error)) <= 200
            else:
                assert not failed or path == "result.isError"
                assert len(answer.offers) + answer.skipped + answer.hidden_city == answer.results
