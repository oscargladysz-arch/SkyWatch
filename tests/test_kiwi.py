"""The search loop of one run (ARCHITECTURE.md §5.4, §5.6, §5.8): the session, the rounds of searches of a trip, what an
answer means, when the run ends and what it leaves behind. skywatch.ingest.kiwi and skywatch.ingest.provider.

A scripted server stands behind httpx.MockTransport. Its answers take one second each on a clock that only they and
the pauses move, so no test waits. `run_loop` checks the rules of conduct on every run of this file.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from skywatch.history.offers import OfferStore
from skywatch.ingest.http import HttpClient
from skywatch.ingest.kiwi import KiwiProvider
from skywatch.ingest.pipeline import run_ingestion
from skywatch.ingest.plan import plan_trips
from skywatch.ingest.provider import ProviderState, provider_status
from skywatch.models import Flight, LookupRecord, ProviderStatus, StopReason
from skywatch.trips import Trip, TripContext, trip_universe
from tests.fixtures.core import make_ctx, make_offer, make_settings, make_store, make_trip, small_catalog

SAVED = Path(__file__).parent / "fixtures" / "kiwi"
AT = "2026-12-22T07:17:05Z"  # the start of the run
CTX = make_ctx(date(2026, 12, 22))
TRIPS = {trip.key: trip for trip in trip_universe(small_catalog(), CTX)}

WEEKEND = TRIPS["REK:long_weekend"]  # four planned searches
LONG = TRIPS["TYO:break_11@postgrad-2027"]  # two
REK, LIM, NCE = (TRIPS[f"{city}:break_8@spring-2027"] for city in ("REK", "LIM", "NCE"))  # one each
SINGLES = [REK, LIM, NCE, *(TRIPS[f"{city}:break_8@postgrad-2027"] for city in ("REK", "LIM", "NCE"))]


# ---- the answers of the server ---------------------------------------------------------------------


@dataclass(frozen=True)
class Reply:
    """One answer. The id of the request takes the place of "@id" in the body."""

    status: int = 200
    body: str = ""
    seconds: float = 1
    headers: Mapping[str, str] = field(default_factory=dict)


Script = Reply | Exception


def _result(result: Mapping[str, Any], **headers: str) -> Reply:
    body = json.dumps({"jsonrpc": "2.0", "id": "@id", "result": result})
    return Reply(body=body, headers={name.replace("_", "-"): value for name, value in headers.items()})


def _hello(version: str = "2025-06-18", session: str | None = None) -> Reply:
    """The answer to `initialize`."""
    return _result({"protocolVersion": version}, **({} if session is None else {"mcp_session_id": session}))


def _content(itineraries: Sequence[Any], **changes: Any) -> Reply:
    content = {"currency": "USD", "error": None, "itineraries": itineraries, **changes}
    return _result({"isError": False, "structuredContent": content})


_DAYS = {  # days that fit each slot; home a day earlier does not
    "long_weekend": ("2027-04-08", "2027-04-11"),
    "break_8@spring-2027": ("2027-03-05", "2027-03-12"),
    "break_8@postgrad-2027": ("2027-06-07", "2027-06-14"),
    "break_11@postgrad-2027": ("2027-06-07", "2027-06-17"),
}


def _itinerary(trip: Trip, kind: str, price: int, days: tuple[str, str]) -> dict[str, Any]:
    depart, back = days
    if kind == "d":
        back = (date.fromisoformat(back) - timedelta(days=1)).isoformat()
    out_minutes = (trip.max_travel_minutes or 0) + 1 if kind == "t" else 345
    home = "DCA" if kind == "a" else "EWR"
    offer = make_offer(price, depart, back, dest=trip.airports[0], home=home, minutes=(out_minutes, 375))

    def flight(leg: Flight) -> dict[str, Any]:
        ends = {"from": leg.origin, "to": leg.dest, "departureTime": leg.departs, "arrivalTime": leg.arrives}
        return {"durationSeconds": leg.minutes * 60, "segments": [{**ends, "carrierName": "Icelandair"}]}

    return {
        "id": "a|b|c" if kind == "h" else "a|b",
        "tripType": "oneway" if kind == "x" else "return",
        "price": price,
        "outbound": flight(offer.outbound),
        "inbound": flight(offer.inbound),
    }


def _page(trip: Trip, text: str = "", days: tuple[str, str] | None = None) -> Reply:
    """An answer with these round trips, such as 'h645*4 d663 f671': f fits the trip, d is home a day too early, a comes
    back into another home area, t is too slow, h is a hidden-city ticket and x breaks the format."""
    itineraries = []
    for item in text.split():
        price, _, count = item[1:].partition("*")
        itineraries += [_itinerary(trip, item[0], int(price), days or _DAYS[trip.slot.id])] * int(count or 1)
    return _content(itineraries)


def _saved(name: str) -> Reply:
    """A real answer of the source."""
    text = (SAVED / name).read_bytes().decode("utf-8")
    return Reply(body=re.sub(r'(?<="jsonrpc":"2\.0","id":)\d+', '"@id"', text, count=1))


# ---- one run ---------------------------------------------------------------------------------------


class Server:
    """Answers every kind of message from its own script. A search that no script expects fails the test."""

    def __init__(
        self, searches: Sequence[Script], opening: Sequence[Script] = (), notified: Sequence[Script] = ()
    ) -> None:
        self.now = 1000.0
        self.pauses: list[float] = []
        self.requests: list[httpx.Request] = []
        self._scripts = {
            "initialize": [*opening, *[_hello()] * 20],
            "notifications/initialized": [*notified, *[Reply(202)] * 20],
            "tools/call": list(searches),
        }

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.pauses.append(seconds)
        self.now += seconds

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        message = json.loads(request.content)
        script = self._scripts[message["method"]]
        assert script, f"a search too many: {message}"
        reply = script.pop(0)
        if isinstance(reply, Exception):
            self.now += 1
            raise reply
        self.now += reply.seconds
        body = reply.body.replace('"@id"', str(message.get("id")))
        return httpx.Response(reply.status, text=body, headers=dict(reply.headers))


@dataclass
class Run:
    state: ProviderState
    records: list[LookupRecord]
    store: OfferStore
    server: Server

    @property
    def status(self) -> ProviderStatus:
        return provider_status(self.state.stop_reason, answered=self.state.answered)

    @property
    def messages(self) -> list[dict[str, Any]]:
        return [json.loads(request.content) for request in self.server.requests]

    @property
    def arguments(self) -> list[dict[str, Any]]:
        """What each search asked for."""
        return [message["params"]["arguments"] for message in self.messages if message["method"] == "tools/call"]

    @property
    def searches(self) -> list[LookupRecord]:
        return [record for record in self.records if record.trip is not None]

    @property
    def outcomes(self) -> list[str | None]:
        return [record.outcome or record.signal for record in self.searches]

    def known(self, trip: Trip) -> tuple[str, str | None, list[int]] | None:
        """(tried, checked, prices) of the trip in the store."""
        record = self.store.record(trip)
        return None if record is None else (record.tried_at, record.checked_at, [o.price_usd for o in record.offers])


def run_loop(
    trips: Sequence[Trip],
    searches: Sequence[Script] = (),
    *,
    opening: Sequence[Script] = (),
    notified: Sequence[Script] = (),
    store: OfferStore | None = None,
    ctx: TripContext = CTX,
    **kiwi: Any,
) -> Run:
    """Check these trips; `searches`, `opening` and `notified` are the answers of the server, `kiwi` are settings."""
    settings = make_settings({"kiwi": kiwi})
    server, records = Server(searches, opening, notified), list[LookupRecord]()
    store = OfferStore() if store is None else store
    with HttpClient(
        base_url=settings.kiwi.base_url,
        user_agent=settings.kiwi.user_agent,
        timeout_seconds=settings.kiwi.timeout_seconds,
        transport=httpx.MockTransport(server),
        clock=server.clock,
    ) as client:
        provider = KiwiProvider(settings, ctx, client, clock=server.clock, sleep=server.sleep)
        state = provider.run(trips, store, at=AT, report=records.append)
    run = Run(state, records, store, server)
    _check_conduct(run, settings.kiwi.min_gap_seconds)
    return run


def _check_conduct(run: Run, gap: float) -> None:
    """What holds for every run: honest requests to the base URL only, a pause before each but the first, no other
    tool, no search sent twice, and one record for each request."""
    for request, message in zip(run.server.requests, run.messages, strict=True):
        assert (request.method, request.url) == ("POST", httpx.URL("https://mcp.kiwi.com"))
        assert request.headers["user-agent"] == "SkyWatch/1.0 (personal flight-deal monitor)"
        assert message["method"] in ("initialize", "notifications/initialized", "tools/call")
        assert message["method"] != "tools/call" or message["params"]["name"] == "search-flight"
    requests, searches = len(run.messages), [json.dumps(arguments) for arguments in run.arguments]
    assert len(set(searches)) == len(searches)
    ids = [message["id"] for message in run.messages if "id" in message]
    assert len(set(ids)) == len(ids)
    ended_in_a_pause = run.state.stop_reason == "time_budget"
    assert run.server.pauses == [gap] * (requests - 1 + ended_in_a_pause)
    assert [record.seq for record in run.records] == list(range(1, requests + 1))
    assert (run.state.requests, run.state.searches) == (requests, len(searches))


# ---- the session -----------------------------------------------------------------------------------


@pytest.mark.parametrize("session", [None, "s-17"])
def test_a_run_opens_one_session_and_names_it_in_every_later_request(session: str | None) -> None:
    run = run_loop([REK, LIM], [_page(REK), _page(LIM)], opening=[_hello("2025-03-26", session)])
    methods = [message["method"] for message in run.messages]
    assert methods == ["initialize", "notifications/initialized", "tools/call", "tools/call"]
    headers = [request.headers for request in run.server.requests]
    named = [(sent.get("mcp-protocol-version"), sent.get("mcp-session-id")) for sent in headers]
    assert named == [(None, None), *[("2025-03-26", session)] * 3]  # the version is the one the server answered


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (Reply(502), "HTTP 502"),
        (Reply(404, "{}"), "HTTP 404"),
        (httpx.ConnectTimeout("timed out"), "ConnectTimeout: timed out"),
        (Reply(200), ""),
        (_result({"serverInfo": {}}), ""),  # no protocol version
    ],
    ids=["HTTP 502", "HTTP 404", "timeout", "empty", "no version"],
)
def test_a_failed_initialize_is_sent_again_after_the_pause(reply: Script, error: str) -> None:
    run = run_loop([REK], [_page(REK, "f500")], opening=[reply])
    methods = [message["method"] for message in run.messages]
    assert methods == ["initialize", "initialize", "notifications/initialized", "tools/call"]
    first, second, third, _ = run.records
    assert (first.trip, first.search, first.outcome, first.signal) == (None, "", None, None)
    assert first.error and error in first.error
    assert (second.error, third.error) == (None, None)
    assert (run.state.stop_reason, run.state.last_error, run.known(REK)) == ("all_checked", None, (AT, AT, [500]))


def test_a_server_that_opens_no_session_ends_the_run_without_a_search() -> None:
    run = run_loop([REK, LIM], opening=[Reply(503)] * 5)
    assert [message["method"] for message in run.messages] == ["initialize"] * 5
    assert (run.state.stop_reason, run.status) == ("error_streak", "error")
    assert run.state.notes == ["5 failed requests in a row; last: HTTP 503"]
    assert run.store.trip_keys() == []


@pytest.mark.parametrize(
    ("reply", "error"),
    [(Reply(500), "HTTP 500"), (Reply(404, "{}"), "HTTP 404"), (httpx.ReadTimeout("late"), "ReadTimeout: late")],
    ids=["HTTP 500", "HTTP 404", "timeout"],
)
def test_a_failed_notification_changes_nothing(reply: Script, error: str) -> None:
    run = run_loop([REK], [_page(REK, "f500")], notified=[reply], max_error_streak=1)
    assert [message["method"] for message in run.messages] == ["initialize", "notifications/initialized", "tools/call"]
    assert (run.records[1].trip, run.records[1].outcome, run.records[1].error) == (None, None, error)
    assert (run.state.stop_reason, run.state.notes, run.outcomes) == ("all_checked", [], ["found"])


def test_after_a_404_the_session_is_opened_again_and_the_search_is_not_repeated() -> None:
    searches = [_page(REK, "f500"), Reply(404, "{}"), _page(NCE, "f700")]
    run = run_loop([REK, LIM, NCE], searches, opening=[_hello(session="s-1"), _hello(session="s-2")])
    sent = [request.headers.get("mcp-session-id") for request in run.server.requests]
    assert list(zip([message["method"] for message in run.messages], sent, strict=True)) == [
        ("initialize", None),
        ("notifications/initialized", "s-1"),
        ("tools/call", "s-1"),
        ("tools/call", "s-1"),
        ("initialize", None),
        ("notifications/initialized", "s-2"),
        ("tools/call", "s-2"),
    ]
    assert [arguments["flyTo"] for arguments in run.arguments] == ["KEF,RKV", "LIM", "NCE"]
    assert (run.known(LIM), run.known(NCE)) == ((AT, None, []), (AT, AT, [700]))


def test_a_server_that_forgets_every_session_ends_the_run() -> None:
    run = run_loop(SINGLES, [Reply(404, "{}")] * 5)
    assert (run.state.stop_reason, run.state.requests, run.state.searches) == ("error_streak", 15, 5)
    assert run.state.notes == ["5 failed requests in a row; last: HTTP 404"]


# ---- the searches of a trip ------------------------------------------------------------------------


def test_the_planned_searches_of_a_trip_ask_for_all_its_airports_in_turn() -> None:
    asked = run_loop([WEEKEND], [_page(WEEKEND)] * 4).arguments
    assert [(arguments.pop("departureDate"), arguments.pop("departureDateTo")) for arguments in asked] == [
        ("24/12/2026", "18/03/2027"),
        ("25/03/2027", "01/07/2027"),
        ("08/07/2027", "23/09/2027"),
        ("30/09/2027", "16/12/2027"),
    ]
    assert asked == [
        {
            "flyFrom": "EWR,JFK,PHL,IAD,BWI,DCA",
            "flyTo": "KEF,RKV",
            "nights_in_dst_from": 2,
            "nights_in_dst_to": 3,
            "fly_days": "4",
            "ret_fly_days": "0",
            "dtime_from": 5,
            "max_fly_duration": 7,
            "adults": 1,
            "cabinClass": "M",
            "currency": "USD",
            "sort": "price",
            "allow_self_transfer": False,
            "allow_diff_airport_connection": False,
        }
    ] * 4


def test_only_a_city_of_the_settings_is_asked_for_with_self_transfers() -> None:
    funafuti = TRIPS["FUN:break_11@postgrad-2027"]
    run = run_loop([funafuti, LONG], [_page(LONG)] * 4)
    assert ["allow_self_transfer" in arguments for arguments in run.arguments] == [False, False, True, True]


def test_the_offers_of_all_searches_of_a_trip_count_together() -> None:
    searches = [
        _page(WEEKEND, "f516", ("2027-01-21", "2027-01-24")),
        _page(WEEKEND, "d400 f460"),
        _page(WEEKEND),
        _page(WEEKEND, "f480", ("2027-10-07", "2027-10-10")),
    ]
    run = run_loop([WEEKEND, REK], [*searches, _page(REK, "d300")])
    assert run.outcomes == ["found", "found", "empty", "found", "empty"]
    assert run.known(WEEKEND) == (AT, AT, [460, 480, 516])
    assert run.known(REK) == (AT, AT, [])  # nothing that fits is an answer too
    assert (run.state.checked, run.state.priced) == ({WEEKEND.key, REK.key}, {WEEKEND.key})


def test_a_first_fare_on_the_second_page_is_found() -> None:
    """The lists of Stockholm after graduation on 2026-12-22, here for Tokyo."""
    run = run_loop(
        [LONG],
        [
            _page(LONG, "h645*4 h646 h652*7 d663*3"),
            _page(LONG, "h645*15"),
            _page(LONG, "d663*3 d668 f671 f678 f702 d703*4 f713*2 f714 a773"),
            _page(LONG, "h647*3 h652*7 f653 d653 f654 d664*2"),
        ],
    )
    asked = [(a["nights_in_dst_from"], a["nights_in_dst_to"], a.get("price_from")) for a in run.arguments]
    assert asked == [(7, 9, None), (10, 20, None), (7, 9, 663), (10, 20, 646)]
    assert [record.follow_up for record in run.searches] == [False, False, True, True]
    assert run.known(LONG) == (AT, AT, [653])
    assert run.state.notes == ["37 itineraries skipped (hidden-city tickets)"]


def test_a_first_fare_on_the_third_page_is_found() -> None:
    """The lists of Copenhagen after graduation on 2026-12-22, here for Nice."""
    nice = TRIPS["NCE:break_8@postgrad-2027"]
    pages = ["d754 h762*2 h763*3 h764*9", "h764*15", "f766 d770 d793 d795 f799"]
    run = run_loop([nice], [_page(nice, page) for page in pages])
    assert [arguments.get("price_from") for arguments in run.arguments] == [None, 764, 765]
    assert run.known(nice) == (AT, AT, [766])


def test_a_trip_gets_at_most_four_rounds_and_then_has_its_answer() -> None:
    searches = [
        _page(REK, "a600 d610"),  # back into another home area
        _page(REK, "t650"),  # from New York: too slow
        _page(REK),  # from Philadelphia
        _page(REK, "h700*14 d750"),  # from Washington: a full list
        _page(REK, "d800*14 d900"),
        _page(REK, "d760"),
        _page(REK, "d910*15"),  # a next page would be the fifth round
    ]
    run = run_loop([REK, LIM], [*searches, _page(LIM, "f600")])
    window = "out 2027-03-04..2027-03-07, back 2027-03-10..2027-03-14, 5-9 nights"
    assert [(record.follow_up, record.search) for record in run.searches[:-1]] == [
        (False, f"EWR,JFK,PHL,IAD,BWI,DCA {window}, at most 11 h"),
        (True, f"EWR,JFK {window}, at most 11 h"),
        (True, f"PHL {window}, at most 11 h"),
        (True, f"IAD,BWI,DCA {window}, at most 11 h"),
        (True, f"EWR,JFK {window}, at most 10 h"),
        (True, f"IAD,BWI,DCA {window}, at most 11 h, from $750"),
        (True, f"EWR,JFK {window}, at most 10 h, from $900"),
    ]
    assert run.known(REK) == (AT, AT, [])
    assert run.known(LIM) == (AT, AT, [600])  # and the run goes on
    assert (run.state.checked, run.state.priced) == ({REK.key, LIM.key}, {LIM.key})


def test_a_round_in_which_something_fits_is_finished_and_only_lists_that_go_on_below_its_price_are_followed() -> None:
    # back into another home area; then from New York and from Philadelphia
    first_round = [_page(REK, "a600"), _page(REK, "f650 t660"), _page(REK)]
    run = run_loop([REK], [*first_round, _page(REK, "d700*15")])  # from Washington
    assert run.outcomes == ["empty", "found", "empty", "empty"]
    assert run.known(REK) == (AT, AT, [650])

    run = run_loop([REK], [*first_round, _page(REK, "d640*14 d645"), _page(REK, "d645*2 f648 d649*12")])
    assert run.outcomes == ["empty", "found", "empty", "empty", "found"]
    assert [arguments.get("price_from") for arguments in run.arguments] == [None, None, None, None, 645]
    assert run.known(REK) == (AT, AT, [648])  # one price per pair of dates


def test_the_cheapest_price_of_an_earlier_round_counts_in_every_later_one() -> None:
    lists = ["f520", "f500 f540", "d300*14 d400", "d480*15", "d400*14 d450", "d481*15", "d450*14 d500", "d482*3"]
    run = run_loop([WEEKEND], [_page(WEEKEND, text) for text in lists])
    assert [arguments.get("price_from") for arguments in run.arguments] == [None] * 4 + [400, 481, 450, 482]
    assert run.known(WEEKEND) == (AT, AT, [500])


# ---- what an answer means --------------------------------------------------------------------------

_LIST = _page(REK, "f500").body

FAILURES: dict[str, tuple[Script, str, str]] = {
    "no connection": (httpx.ConnectError("[Errno 61] Connection refused"), "error", "ConnectError: [Errno 61]"),
    "an answer after 60 s": (Reply(body=_LIST, seconds=60), "error", "DeadlineExceeded"),
    "HTTP 500": (Reply(500, _LIST), "error", "HTTP 500"),
    "HTTP 500 with JSON about a captcha": (Reply(500, '{"error":"captcha service down"}'), "error", "HTTP 500"),
    "the page of a gateway": (Reply(502, "<html><h1>Bad gateway</h1></html>"), "error", "HTTP 502"),
    "HTTP 400": (Reply(400, _LIST), "invalid", "HTTP 400"),
    "HTTP 404": (Reply(404, "not found"), "invalid", "HTTP 404"),
    "nothing": (Reply(200), "invalid", ""),
    "no list": (Reply(200, "come back later"), "invalid", ""),
    "the answer to another request": (Reply(body=_LIST.replace('"@id"', "999")), "invalid", ""),
    "a failure of the tool": (_result({"isError": True, "content": []}), "invalid", ""),
    "dates in the past": (_saved("search_past.txt"), "invalid", "These dates are in the past"),
    "another currency": (_content([_itinerary(REK, "f", 500, _DAYS[REK.slot.id])], currency="EUR"), "invalid", "EUR"),
    "no itinerary that can be read": (_page(REK, "x500 x510"), "invalid", ""),
}


@pytest.mark.parametrize(("reply", "outcome", "error"), FAILURES.values(), ids=FAILURES)
def test_a_search_without_a_usable_answer_fails_its_trip_only(reply: Script, outcome: str, error: str) -> None:
    run = run_loop([REK, LIM], [reply, _page(LIM, "f600")])
    failed, found = run.searches
    assert (failed.trip, failed.outcome, failed.signal, failed.results) == (REK.key, outcome, None, 0)
    assert failed.error and error in failed.error
    assert (found.trip, found.outcome, found.error) == (LIM.key, "found", None)
    assert (run.known(REK), run.known(LIM)) == ((AT, None, []), (AT, AT, [600]))
    assert (run.state.answered, run.state.checked, run.state.priced) == (1, {LIM.key}, {LIM.key})
    assert (run.state.stop_reason, run.state.notes, run.state.last_error) == ("all_checked", [], None)
    assert run.status == "ok"


HARD_STOPS: dict[str, tuple[Reply, str, str]] = {
    "HTTP 401": (Reply(401), "http_block", "HTTP 401 from the source after 4 requests"),
    "HTTP 403 with a page": (Reply(403, "<html>"), "http_block", "HTTP 403 from the source after 4 requests"),
    "HTTP 429": (Reply(429), "http_block", "HTTP 429 from the source after 4 requests"),
    "a redirect": (
        Reply(302, _LIST, headers={"location": "https://www.kiwi.com/en/?from=mcp"}),
        "redirect",
        "redirect to https://www.kiwi.com/en/ after 4 requests (not followed)",
    ),
    "HTTP 304": (Reply(304), "redirect", "redirect to (no Location header) after 4 requests (not followed)"),
    "a page": (Reply(200, "<html>Just a moment...</html>"), "bot_check", "bot-check page after 4 requests"),
    "blank lines, then a page": (Reply(200, "\r\n\t <!doctype html>"), "bot_check", "bot-check page after 4 requests"),
    "a page with HTTP 404": (Reply(404, "<html>"), "bot_check", "bot-check page after 4 requests"),
    "a challenge": (Reply(503, "<html><p>Challenge</p>"), "bot_check", "bot-check page after 4 requests"),
    "a captcha": (Reply(500, "<html>Solve this CAPTCHA</html>"), "bot_check", "bot-check page after 4 requests"),
}


@pytest.mark.parametrize(("reply", "signal", "note"), HARD_STOPS.values(), ids=HARD_STOPS)
def test_a_sign_that_the_requests_are_not_wanted_ends_the_run_at_once(reply: Reply, signal: str, note: str) -> None:
    store = make_store((LIM, "2026-12-15T07:17:05Z", [make_offer(640, "2027-03-05", "2027-03-12", dest="LIM")]))
    run = run_loop([REK, LIM, NCE], [_page(REK, "f500"), reply], store=store)  # no third search is expected
    last = run.records[-1]
    assert (last.seq, last.trip, last.outcome, last.signal, last.error) == (4, LIM.key, None, signal, note)
    assert (run.state.stop_reason, run.state.notes, run.state.last_error) == (signal, [note], note)
    assert run.status == "blocked"  # although the first search was answered
    assert run.known(REK) == (AT, AT, [500])
    assert run.known(LIM) == ("2026-12-15T07:17:05Z", "2026-12-15T07:17:05Z", [640])
    assert run.known(NCE) is None


def test_a_hard_stop_counts_from_the_first_request_on() -> None:
    at_the_door = run_loop([REK], opening=[Reply(403)])
    assert at_the_door.state.notes == ["HTTP 403 from the source after 1 request"]
    at_the_notification = run_loop([REK], notified=[Reply(429)])
    assert at_the_notification.state.notes == ["HTTP 429 from the source after 2 requests"]
    for run in (at_the_door, at_the_notification):
        assert (run.state.stop_reason, run.status, run.state.searches) == ("http_block", "blocked", 0)
        assert (run.records[-1].trip, run.records[-1].signal) == (None, "http_block")


def test_one_failed_search_leaves_a_trip_with_the_prices_it_had() -> None:
    store = make_store((WEEKEND, "2026-12-15T07:17:05Z", [make_offer(489, "2027-06-03", "2027-06-06")]))
    run = run_loop([WEEKEND, REK], [_page(WEEKEND, "f460"), Reply(502), _page(REK, "f500")], store=store)
    assert run.outcomes == ["found", "error", "found"]  # two of the four planned searches are not sent
    assert run.known(WEEKEND) == (AT, "2026-12-15T07:17:05Z", [489])
    assert (run.state.answered, run.state.checked) == (2, {REK.key})


def test_a_failed_follow_up_counts_like_any_other_search() -> None:
    run = run_loop([REK], [_page(REK, "d700*15"), Reply(400)])
    assert run.outcomes == ["empty", "invalid"]
    assert run.known(REK) == (AT, None, [])


@pytest.mark.parametrize(
    ("last", "kiwi", "stop_reason", "tried"),
    [
        pytest.param([Reply(502)], {}, "all_checked", AT, id="the search fails"),
        pytest.param([Reply(429)], {}, "http_block", "2026-12-16T07:17:05Z", id="hard stop"),
        pytest.param([], {"max_requests_per_run": 4}, "request_budget", "2026-12-16T07:17:05Z", id="request budget"),
        pytest.param([], {"time_budget_seconds": 24}, "time_budget", "2026-12-16T07:17:05Z", id="time budget"),
    ],
)
def test_a_trip_keeps_the_prices_it_had_when_the_search_for_a_cheaper_fare_gets_no_answer(
    last: list[Script], kiwi: dict[str, int], stop_reason: str, tried: str
) -> None:
    store = make_store((WEEKEND, "2026-12-16T07:17:05Z", [make_offer(489)]))
    planned = [_page(WEEKEND, text) for text in ("f500", "", "d300*14 d400", "")]
    run = run_loop([WEEKEND], [*planned, *last], store=store, **kiwi)
    assert run.outcomes[:4] == ["found", "empty", "empty", "empty"]
    assert run.state.stop_reason == stop_reason
    assert run.known(WEEKEND) == (tried, "2026-12-16T07:17:05Z", [489])
    assert (run.state.checked, run.state.priced) == (set(), set())


# ---- when the run ends -----------------------------------------------------------------------------


def test_an_empty_plan_sends_nothing() -> None:
    run = run_loop([])
    assert (run.state, run.records, run.status) == (ProviderState(stop_reason="all_checked"), [], "ok")


def test_five_failed_requests_in_a_row_end_the_run() -> None:
    failures = [Reply(502), Reply(400), httpx.ReadTimeout("timed out"), Reply(200), Reply(503)]
    run = run_loop(SINGLES, failures)
    note = "5 failed requests in a row; last: HTTP 503"
    assert (run.state.stop_reason, run.state.notes, run.state.last_error) == ("error_streak", [note], note)
    assert run.status == "error"
    assert [run.known(trip) for trip in SINGLES] == [*[(AT, None, [])] * 4, None, None]  # the fifth trip is cut off


def test_an_answered_search_ends_a_row_of_failures() -> None:
    searches = [Reply(502), _page(LIM, "f600"), Reply(400), _page(REK), Reply(502)]
    run = run_loop(SINGLES, [*searches, Reply(400)], max_error_streak=2)
    assert run.state.notes == ["2 failed requests in a row; last: HTTP 400"]
    assert (run.state.searches, run.state.answered, run.status) == (6, 2, "ok")
    run = run_loop([REK], [Reply(502)], max_error_streak=1)
    assert run.state.notes == ["1 failed request in a row; last: HTTP 502"]


@pytest.mark.parametrize(
    ("budget", "requests", "seconds"),
    [(12, 3, 9.0), (13, 4, 13.0)],
)
def test_the_time_budget_is_checked_after_each_pause(budget: int, requests: int, seconds: float) -> None:
    """With answers after one second and pauses of three the requests begin after 0, 4, 8, 12 and 16 seconds."""
    run = run_loop([WEEKEND], [_page(WEEKEND, "f460")] * 2, time_budget_seconds=budget)
    assert (run.state.stop_reason, run.state.requests, run.state.loop_seconds) == ("time_budget", requests, seconds)
    assert (run.state.notes, run.state.last_error, run.status) == ([], None, "ok")
    assert (run.known(WEEKEND), run.state.checked) == (None, set())


@pytest.mark.parametrize(
    ("budget", "searches", "checked", "stop_reason"),
    [
        pytest.param(7, 7, [WEEKEND, REK, LONG], "all_checked", id="exactly enough"),
        pytest.param(6, 5, [WEEKEND, REK], "request_budget", id="one short of the last trip"),
        pytest.param(4, 4, [WEEKEND], "request_budget", id="used up"),
        pytest.param(3, 3, [], "request_budget", id="less than the first trip needs"),
    ],
)
def test_a_trip_begins_when_its_planned_searches_fit_into_the_budget_and_the_first_one_always(
    budget: int, searches: int, checked: list[Trip], stop_reason: str
) -> None:
    answers = [_page(WEEKEND, "f460")] * 4 + [_page(REK, "f500")] + [_page(LONG, "f900")] * 2
    run = run_loop([WEEKEND, REK, LONG], answers, max_requests_per_run=budget)
    assert (run.state.stop_reason, run.state.searches, run.state.requests) == (stop_reason, searches, searches + 2)
    assert run.state.checked == {trip.key for trip in checked}
    assert run.store.trip_keys() == sorted(run.state.checked)
    assert (run.state.notes, run.status) == ([], "ok")


@pytest.mark.parametrize(
    ("last", "kiwi", "stop_reason"),
    [
        pytest.param([], {"time_budget_seconds": 13}, "time_budget", id="time budget"),
        pytest.param([_page(REK, "d700*15")] * 3, {"max_requests_per_run": 5}, "request_budget", id="request budget"),
        pytest.param([Reply(502)], {"max_error_streak": 1}, "error_streak", id="error streak"),
        pytest.param([Reply(429)], {}, "http_block", id="hard stop"),
    ],
)
def test_a_trip_that_is_cut_off_keeps_its_record_and_comes_first_in_the_next_run(
    last: list[Script], kiwi: dict[str, int], stop_reason: str
) -> None:
    tuesday, wednesday, thursday = (f"2026-12-{day}T07:17:05Z" for day in (15, 16, 17))
    store = make_store((REK, tuesday, []), (WEEKEND, wednesday, [make_offer(489)]), (LIM, thursday, None))
    trips = [LIM, REK, WEEKEND]
    run = run_loop(
        plan_trips(trips, store, []), [_page(REK, "f500"), _page(WEEKEND, "d700*15"), *last], store=store, **kiwi
    )
    assert (run.state.stop_reason, run.state.checked) == (stop_reason, {REK.key})
    assert run.known(WEEKEND) == (wednesday, wednesday, [489])
    assert plan_trips(trips, store, []) == [WEEKEND, LIM, REK]


# ---- what the run leaves behind --------------------------------------------------------------------


def test_the_records_say_what_was_asked_and_found() -> None:
    searches = [_page(REK, "t400 h410 d420"), _page(REK, "f520 f510 d400 x530"), Reply(400, seconds=0.2), Reply(403)]
    run = run_loop([REK, LIM, NCE], searches)
    window = "EWR,JFK,PHL,IAD,BWI,DCA out 2027-03-04..2027-03-07, back 2027-03-10..2027-03-14, 5-9 nights"
    planned, narrower = f"{window}, at most 11 h", f"{window}, at most 10 h"
    nothing = {"signal": None, "results": 0, "fitting": 0, "cheapest": None}
    opening = {"trip": None, "search": "", "follow_up": False, "outcome": None, "error": None, **nothing}
    answered = {"provider": "kiwi", "signal": None, "http_status": 200, "latency_ms": 1000, "error": None}
    assert run.records == [
        LookupRecord(seq=1, provider="kiwi", http_status=200, latency_ms=1000, **opening),
        LookupRecord(seq=2, provider="kiwi", http_status=202, latency_ms=1000, **opening),
        LookupRecord(seq=3, trip=REK.key, search=planned, follow_up=False, outcome="empty", results=3, fitting=0,
                     cheapest=None, **answered),
        LookupRecord(seq=4, trip=REK.key, search=narrower, follow_up=True, outcome="found", results=4, fitting=2,
                     cheapest=510, **answered),
        LookupRecord(seq=5, provider="kiwi", trip=LIM.key, search=planned, follow_up=False, outcome="invalid",
                     http_status=400, latency_ms=200, error="HTTP 400", **nothing),
        LookupRecord(seq=6, provider="kiwi", trip=NCE.key, search=planned, follow_up=False, outcome=None,
                     http_status=403, latency_ms=1000, error="HTTP 403 from the source after 6 requests",
                     **{**nothing, "signal": "http_block"}),
    ]
    assert run.state.loop_seconds == 20.2  # to the end of the last answer: 5.2 s of answers and five pauses


def test_the_error_of_a_record_has_at_most_200_characters() -> None:
    run = run_loop([REK], [Reply(307, headers={"location": f"https://www.kiwi.com/{'x' * 300}?token=1"})])
    error = run.records[-1].error or ""
    assert error.startswith("redirect to https://www.kiwi.com/xxx")
    assert len(error) == 200


def test_an_unexpected_exception_leaves_the_state_as_far_as_the_run_came() -> None:
    """run_ingestion contains the exception and reports this state."""
    server, store = Server([_page(REK, "f500"), RuntimeError("a bug")]), OfferStore()
    with HttpClient(
        base_url="https://mcp.kiwi.com", user_agent="test", timeout_seconds=60, transport=httpx.MockTransport(server)
    ) as client:
        provider = KiwiProvider(make_settings(), CTX, client, clock=server.clock, sleep=server.sleep)
        with pytest.raises(RuntimeError, match="a bug"):
            provider.run([REK, LIM], store, at=AT, report=lambda record: None)
    state = provider.state
    assert (state.stop_reason, state.requests, state.searches, state.answered) == (None, 4, 2, 1)
    assert (state.checked, store.trip_keys()) == ({REK.key}, [REK.key])


def test_the_log_has_a_line_for_each_request(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    server = Server([_page(LIM, "t900"), _page(LIM, "f902 d400"), Reply(502), Reply(403)])
    caplog.set_level(logging.INFO, logger="skywatch.ingest.pipeline")
    run_ingestion(
        make_settings({"trips": {"long_weekend": {"enabled": False}, "break_11": {"enabled": False}}}),
        small_catalog(),
        data_dir=tmp_path,
        now=datetime(2026, 12, 22, 7, 17, 5, tzinfo=UTC),
        mode="live",
        telemetry=None,
        transport=httpx.MockTransport(server),
        env={"SKYWATCH_ALLOW_LIVE": "1"},
        sleep=server.sleep,
        clock=server.clock,
    )
    window = "EWR,JFK,PHL,IAD,BWI,DCA out 2027-03-04..2027-03-07, back 2027-03-10..2027-03-14, 5-9 nights"
    assert [line for line in caplog.messages if line.startswith("request ")] == [
        "request 1: opening the session -> ok, 1000 ms",
        "request 2: opening the session -> ok, 1000 ms",
        f"request 3: LIM:break_8@spring-2027 [{window}, at most 11 h] -> empty (0 of 1 fit), 1000 ms",
        f"request 4: LIM:break_8@spring-2027 follow-up [{window}, at most 10 h] "
        "-> found (1 of 2 fit, cheapest $902), 1000 ms",
        f"request 5: REK:break_8@spring-2027 [{window}, at most 11 h] -> error, 1000 ms; HTTP 502",
        f"request 6: NCE:break_8@spring-2027 [{window}, at most 11 h] "
        "-> http_block, 1000 ms; HTTP 403 from the source after 6 requests",
    ]


def test_the_notes_name_the_stop_first_and_then_what_was_left_out() -> None:
    run = run_loop([REK, LIM, NCE], [_page(REK, "x400 h410 f500"), _page(LIM, "h600 d610"), Reply(429)])
    assert run.state.notes == [
        "HTTP 429 from the source after 5 requests",
        "1 itinerary skipped (unexpected format)",
        "2 itineraries skipped (hidden-city tickets)",
    ]
    assert run.state.last_error == "HTTP 429 from the source after 5 requests"
    run = run_loop([REK], [_page(REK, "x400*2 h410 f500")])
    assert run.state.notes == ["2 itineraries skipped (unexpected format)", "1 itinerary skipped (hidden-city tickets)"]
    assert run.state.last_error is None


@pytest.mark.parametrize(
    ("searches", "kiwi", "expected"),
    [
        ([Reply(502), Reply(400)], {}, ("all_checked", "HTTP 400", "ok")),
        ([Reply(502)], {"max_requests_per_run": 1}, ("request_budget", "HTTP 502", "error")),
        ([Reply(502)], {"time_budget_seconds": 12}, ("time_budget", "HTTP 502", "error")),
        ([Reply(502), _page(LIM)], {}, ("all_checked", None, "ok")),
        ([], {"time_budget_seconds": 5}, ("time_budget", "the run ended before its first search", "error")),
    ],
    ids=["all failed", "request budget", "time budget", "one answer", "no failure"],
)
def test_the_last_failure_explains_a_run_without_an_answer(
    searches: list[Script], kiwi: dict[str, int], expected: tuple[str, str | None, str]
) -> None:
    run = run_loop([REK, LIM], searches, **kiwi)
    assert (run.state.stop_reason, run.state.last_error, run.status) == expected
    assert run.state.notes == []


@pytest.mark.parametrize(
    ("limit", "to_tokyo", "prices"),
    [(None, ("found", 4, 2, 1095), [1095]), (1440, ("empty", 4, 0, None), [])],  # those that fit take 28 hours
    ids=["no limit", "24 hours each way"],
)
def test_the_saved_answers_of_the_source_become_prices(limit: int | None, to_tokyo: Any, prices: list[int]) -> None:
    ctx = make_ctx(date(2026, 12, 22), make_settings({"trips": {"break_11": {"max_travel_minutes": limit}}}))
    tokyo = make_trip("TYO:break_11@spring-2027", ctx=ctx)
    empty = _saved("search_empty.txt")
    searches = [_saved("search_long_weekend.txt"), empty, empty, empty, _saved("search_hidden_city.txt"), empty]
    run = run_loop([WEEKEND, tokyo], searches, opening=[_saved("initialize.txt")], ctx=ctx)
    found = [(record.outcome, record.results, record.fitting, record.cheapest) for record in run.searches]
    nothing = ("empty", 0, 0, None)
    assert found == [("found", 4, 3, 460), nothing, nothing, nothing, to_tokyo, nothing]
    assert (run.known(WEEKEND), run.known(tokyo)) == ((AT, AT, [460, 516]), (AT, AT, prices))
    assert run.state.notes == ["1 itinerary skipped (hidden-city tickets)"]


# ---- the status of the source ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("stop_reason", "answered", "status"),
    [
        ("disabled", 0, "disabled"),
        ("http_block", 0, "blocked"),
        ("http_block", 90, "blocked"),
        ("redirect", 1, "blocked"),
        ("bot_check", 0, "blocked"),
        ("all_checked", 0, "ok"),
        ("request_budget", 1, "ok"),
        ("time_budget", 1, "ok"),
        ("error_streak", 1, "ok"),
        ("request_budget", 0, "error"),
        ("time_budget", 0, "error"),
        ("error_streak", 0, "error"),
        (None, 0, "error"),
    ],
)
def test_the_status_is_the_first_rule_that_applies(
    stop_reason: StopReason | None, answered: int, status: ProviderStatus
) -> None:
    assert provider_status(stop_reason, answered=answered) == status
