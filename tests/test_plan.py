"""Which trips a run asks for, in which order and with which searches (ARCHITECTURE.md §5.4). skywatch.ingest.plan.

The expected windows are worked out by hand from the calendar and the trip rules of the test settings. The last section
checks them against round trips built with real time zones: whatever fits a trip gets through one of its searches.
"""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from skywatch.history.baselines import BaselineStore
from skywatch.history.offers import OfferStore
from skywatch.ingest.plan import (
    Answered,
    Search,
    SearchWindow,
    current_deals,
    follow_ups,
    latest_take_off,
    plan_trips,
    planned_searches,
    whole_window,
)
from skywatch.ingest.wire import SearchAnswer
from skywatch.models import Offer
from skywatch.timeutil import iso_utc
from skywatch.trips import Trip, TripContext, misfit, slot_options, trip_universe
from tests.fixtures.core import make_ctx, make_flight, make_offer, make_settings, make_store, make_trip, small_catalog

NOW = datetime(2026, 12, 22, 7, 17, 5, tzinfo=UTC)
TODAY = NOW.date().isoformat()
CTX = make_ctx(NOW.date())  # the first possible departure is 2026-12-23, a Wednesday
UNIVERSE = trip_universe(small_catalog(), CTX)
TRIPS = {trip.key: trip for trip in UNIVERSE}

HOME = ZoneInfo("America/New_York")
NEW_YORK, PHILADELPHIA, WASHINGTON = ("EWR", "JFK"), ("PHL",), ("IAD", "BWI", "DCA")
EVERYWHERE = ("EWR", "JFK", "PHL", "IAD", "BWI", "DCA")
NO_LIMIT: dict[str, Any] = {"trips": {"break_11": {"max_travel_minutes": None}}}

REK, LIM, NCE = (TRIPS[f"{city}:break_8@spring-2027"] for city in ("REK", "LIM", "NCE"))
TYO = TRIPS["TYO:break_11@spring-2027"]
WEEKEND = TRIPS["REK:long_weekend"]


def _ago(hours: float) -> str:
    return iso_utc(NOW - timedelta(hours=hours))


# ---- which trips, in which order -------------------------------------------------------------------


def test_trips_that_were_never_asked_for_go_by_city_rank_slot_and_nation() -> None:
    universe = trip_universe(small_catalog(second_city=True), CTX)
    assert [trip.key for trip in plan_trips(universe, OfferStore(), [])] == [
        "REK:long_weekend",
        *(f"{city}:break_8@spring-2027" for city in ("LIM", "REK", "NCE")),
        *(f"{city}:break_11@spring-2027" for city in ("LIM", "FUN", "REK", "NCE", "TYO")),
        *(f"{city}:break_8@postgrad-2027" for city in ("LIM", "REK", "NCE")),
        *(f"{city}:break_11@postgrad-2027" for city in ("LIM", "FUN", "REK", "NCE", "TYO")),
        *(f"PE2:{slot}" for slot in ("break_8@spring-2027", "break_11@spring-2027")),  # a second city comes last
        *(f"PE2:{slot}" for slot in ("break_8@postgrad-2027", "break_11@postgrad-2027")),
    ]


def test_new_trips_come_first_then_the_deals_then_the_oldest_attempts() -> None:
    lima, nice = TRIPS["LIM:break_11@postgrad-2027"], TRIPS["NCE:break_11@postgrad-2027"]
    changed = TRIPS["FUN:break_11@postgrad-2027"]
    store = make_store(
        (REK, _ago(6), [make_offer(400)]),
        (LIM, _ago(6), [make_offer(600)]),
        (NCE, _ago(30), []),
        (WEEKEND, _ago(30), [make_offer(460)]),  # asked for in the same run as NCE, but its slot comes first
        (lima, _ago(90), [make_offer(900)]),
        (lima, _ago(12), None),  # the newest attempt counts, although it got no answer
        (replace(changed, query="0123456789ab"), _ago(6), []),  # asked for under other rules, so not yet
    )
    universe = [nice, NCE, REK, lima, WEEKEND, changed, LIM]
    # `nice` is a deal without a record: it stays with the new trips
    plan = plan_trips(universe, store, [LIM, nice, REK])
    assert plan == [changed, nice, LIM, REK, WEEKEND, NCE, lima]


def test_every_trip_comes_exactly_once_whatever_is_known_about_it() -> None:
    universe = trip_universe(small_catalog(second_city=True), CTX)
    rng = random.Random(5)
    for _ in range(100):
        store, tried = OfferStore(), {}
        for trip in universe:
            at, kind = _ago(rng.randint(1, 5)), rng.choice(("new", "answered", "failed"))
            if kind == "answered":
                store.put_answer(trip, [], at)
            elif kind == "failed":
                store.put_failure(trip, at)
            if kind != "new":
                tried[trip.key] = at
        deals = rng.sample(universe, rng.randint(0, 6))

        def place(trip: Trip) -> tuple[Any, ...]:
            if trip.key not in tried:
                return (0, trip.coverage_key)
            return (1, deals.index(trip)) if trip in deals else (2, tried[trip.key], trip.coverage_key)

        assert plan_trips(rng.sample(universe, len(universe)), store, deals) == sorted(universe, key=place)


# ---- current deals ---------------------------------------------------------------------------------


def _history(*trips: Trip, days: int = 3) -> BaselineStore:
    """Prices of 1300, 800 and 1000 on the last `days` days before today: the median of all three is 1000."""
    baselines = BaselineStore()
    for trip in trips:
        for ago in range(1, days + 1):
            baselines.observe(trip, (NOW.date() - timedelta(days=ago)).isoformat(), (1300, 800, 1000)[ago - 1])
    return baselines


def _deals(store: OfferStore, baselines: BaselineStore, *, recheck: int = 15, now: datetime = NOW) -> list[Trip]:
    settings = make_settings({"kiwi": {"recheck_deals": recheck}})
    return current_deals(UNIVERSE, store, baselines, settings, CTX, now=now, today=TODAY)


@pytest.mark.parametrize(
    ("price", "days", "is_deal"),
    [
        pytest.param(950, 3, True, id="5.0% below its normal price"),
        pytest.param(951, 3, False, id="4.9% below"),
        pytest.param(950, 2, False, id="one day short of min_baseline_days"),
        pytest.param(500, 0, False, id="no history"),
    ],
)
def test_a_deal_is_well_below_the_price_of_enough_earlier_days(price: int, days: int, is_deal: bool) -> None:
    store = make_store((REK, _ago(6), [make_offer(price)]))
    assert _deals(store, _history(REK, days=days)) == ([REK] if is_deal else [])


def test_the_sample_of_today_is_no_earlier_day() -> None:
    store, baselines = make_store((REK, _ago(6), [make_offer(700)])), _history(REK, days=2)
    baselines.observe(REK, TODAY, 1000)
    assert _deals(store, baselines) == []


def test_the_biggest_drops_come_first_up_to_recheck_deals() -> None:
    prices = {LIM: 880, REK: 550, TYO: 940, NCE: 700, WEEKEND: 1200}
    dearer = make_offer(1300, "2027-06-03", "2027-06-06")  # the cheapest offer of a trip is its price
    store = make_store(*((trip, _ago(6), [make_offer(price), dearer]) for trip, price in prices.items()))
    baselines = _history(*prices)
    assert _deals(store, baselines) == [REK, NCE, LIM, TYO]
    assert _deals(store, baselines, recheck=2) == [REK, NCE]
    assert _deals(store, baselines, recheck=0) == []


@pytest.mark.parametrize(("seconds", "is_deal"), [(0, True), (1, False)])
def test_an_answer_counts_for_exactly_168_hours(seconds: int, is_deal: bool) -> None:
    store = make_store((REK, _ago(168), [make_offer(700)]), (REK, _ago(6), None))  # a failed attempt changes nothing
    assert _deals(store, _history(REK), now=NOW + timedelta(seconds=seconds)) == ([REK] if is_deal else [])


@pytest.mark.parametrize(("price", "is_deal"), [(940, True), (960, False)])
def test_a_departure_that_has_passed_makes_no_deal(price: int, is_deal: bool) -> None:
    gone = make_offer(500, "2026-12-17", "2026-12-20")
    store = make_store((WEEKEND, _ago(140), [gone, make_offer(price)]), (REK, _ago(140), [gone]))
    assert _deals(store, _history(WEEKEND, REK)) == ([WEEKEND] if is_deal else [])


# ---- planned searches ------------------------------------------------------------------------------


def _span(text: str) -> tuple[date, date]:
    first, _, last = text.partition("..")
    return date.fromisoformat(first), date.fromisoformat(last or first)


def _window(out: str, back: str, nights: str, **rest: int) -> SearchWindow:
    """`out` and `back` are one day or two joined by '..' (`back` empty without return dates), `nights` is '7-9'."""
    low, high = map(int, nights.split("-"))
    return SearchWindow(*_span(out), *(_span(back) if back else (None, None)), low, high, **rest)


def _weekends(out: str) -> SearchWindow:
    """Thursday to Sunday, not before 5:00, with flights of up to 6 h out and 6 h 45 back."""
    return _window(out, "", "2-3", depart_weekday=3, return_weekday=6, depart_hour_from=5, max_hours=7)


def _windows(trip: Trip, ctx: TripContext = CTX) -> list[SearchWindow]:
    searches = planned_searches(trip, ctx)
    assert {search.origins for search in searches} == {EVERYWHERE}
    return [search.window for search in searches]


@pytest.mark.parametrize(
    ("horizon_days", "parts"),
    [
        # 49 weekends: those that touch the finals or commencement (Apr 29, May 6, May 13) are left out
        (365, ["2026-12-24..2027-03-18", "2027-03-25..2027-07-01", "2027-07-08..2027-09-23", "2027-09-30..2027-12-16"]),
        (42, ["2026-12-24..2026-12-31", "2027-01-07..2027-01-14", "2027-01-21", "2027-01-28"]),
        (21, ["2026-12-24", "2026-12-31", "2027-01-07"]),
        (5, ["2026-12-24"]),
    ],
)
def test_long_weekends_are_searched_in_up_to_four_parts_of_the_year(horizon_days: int, parts: list[str]) -> None:
    ctx = make_ctx(NOW.date(), make_settings({"search": {"horizon_days": horizon_days}}))
    assert _windows(make_trip("REK:long_weekend", ctx=ctx), ctx) == [_weekends(part) for part in parts]


def test_the_parts_of_the_year_hold_every_weekend_once_and_differ_by_at_most_one() -> None:
    for horizon_days in range(5, 366, 7):
        ctx = make_ctx(NOW.date(), make_settings({"search": {"horizon_days": horizon_days}}))
        trip = make_trip("REK:long_weekend", ctx=ctx)
        weekends = [depart for depart, _ in slot_options(trip.slot, ctx)]
        parts = [[day for day in weekends if w.depart_from <= day <= w.depart_to] for w in _windows(trip, ctx)]
        assert [day for part in parts for day in part] == weekends
        assert len(parts) == min(4, len(weekends))
        assert max(map(len, parts)) - min(map(len, parts)) <= 1


@pytest.mark.parametrize(
    ("key", "today", "expected"),
    [
        # 8 to 10 days are 7 to 9 nights, less up to two that the flights take
        ("REK:break_8@spring-2027", "2026-12-22",
         [_window("2027-03-04..2027-03-07", "2027-03-10..2027-03-14", "5-9", max_hours=11)]),
        ("NCE:break_8@postgrad-2027", "2026-12-22",
         [_window("2027-05-17..2027-07-09", "2027-05-23..2027-07-16", "5-9", max_hours=11)]),
        ("NCE:break_8@postgrad-2027", "2027-07-04",
         [_window("2027-07-05..2027-07-09", "2027-07-11..2027-07-16", "5-9", max_hours=11)]),
        # 11 to 21 days are 10 to 20 nights, less up to three
        ("TYO:break_11@postgrad-2027", "2026-12-22",
         [_window("2027-05-17..2027-07-06", "2027-05-26..2027-07-16", "7-9", max_hours=24),
          _window("2027-05-17..2027-07-06", "2027-05-26..2027-07-16", "10-20", max_hours=24)]),
        ("FUN:break_11@postgrad-2027", "2027-07-04",
         [_window("2027-07-05..2027-07-06", "2027-07-14..2027-07-16", "7-9", max_hours=24),
          _window("2027-07-05..2027-07-06", "2027-07-14..2027-07-16", "10-11", max_hours=24)]),
        # the last possible trip, Jul 6 to 16 or Jul 9 to 16: one search per day on which the flight home takes off
        ("REK:break_11@postgrad-2027", "2027-07-05",
         [_window("2027-07-06", "2027-07-16", "1-10", return_hour_to=22, max_hours=24),
          _window("2027-07-06", "2027-07-15", "1-10", max_hours=24)]),
        ("LIM:break_8@postgrad-2027", "2027-07-08",
         [_window("2027-07-09", "2027-07-16", "1-7", return_hour_to=16, max_hours=11),
          _window("2027-07-09", "2027-07-15", "1-7", max_hours=11)]),
    ],
)
def test_the_searches_of_a_break(key: str, today: str, expected: list[SearchWindow]) -> None:
    ctx = make_ctx(date.fromisoformat(today))
    assert _windows(make_trip(key, ctx=ctx), ctx) == expected


@pytest.mark.parametrize(
    ("zone", "minutes", "until"),
    [
        pytest.param("America/Lima", 401, {"return_hour_to": 16}, id="Lima"),
        pytest.param("Asia/Kolkata", 808, {"return_hour_to": 20}, id="Delhi"),
        pytest.param("Australia/Sydney", 1069, {"return_hour_to": 21}, id="Sydney"),
        pytest.param("Asia/Tokyo", 747, {}, id="Tokyo, where every hour is early enough"),
    ],
)
def test_11_days_in_spring_are_searched_by_the_day_of_the_flight_home(
    zone: str, minutes: int, until: dict[str, int]
) -> None:
    trip = replace(TYO, tz=zone, min_travel_minutes=minutes)
    assert _windows(trip) == [
        _window("2027-03-04", "2027-03-14", "1-10", depart_hour_from=5, max_hours=24, **until),
        _window("2027-03-04", "2027-03-13", "1-10", depart_hour_from=5, max_hours=24),
    ]


def test_a_city_from_which_no_flight_lands_on_the_same_day_gets_one_search() -> None:
    trip = replace(TYO, tz="Pacific/Pago_Pago", min_travel_minutes=1080)
    assert _windows(trip) == [_window("2027-03-04", "2027-03-13", "1-10", depart_hour_from=5, max_hours=24)]


@pytest.mark.parametrize(
    ("trips", "weekend", "spring_11"),
    [
        pytest.param({}, 5, 5, id="later on class days from Washington only"),
        pytest.param({"class_day_from_hour": dict.fromkeys(EVERYWHERE, 18)}, 5, 18, id="later on class days from everywhere"),
        pytest.param({"first_day_from_hour": 0, "class_day_from_hour": None}, 0, 0, id="any hour"),
        pytest.param({"first_day_from_hour": 17, "class_day_from_hour": None}, 17, 17, id="one hour for every first day"),
    ],
)
def test_a_window_begins_at_the_first_hour_that_counts_on_one_of_its_days_at_one_of_its_airports(
    trips: dict[str, Any], weekend: int, spring_11: int
) -> None:
    ctx = make_ctx(NOW.date(), make_settings({"trips": trips}))
    first_hours = {
        slot: {window.depart_hour_from for window in _windows(make_trip(f"REK:{slot}", ctx=ctx), ctx)}
        for slot in ("long_weekend", "break_11@spring-2027", "break_8@spring-2027", "break_11@postgrad-2027")
    }
    assert first_hours == {
        "long_weekend": {weekend},  # Thursdays with and without classes
        "break_11@spring-2027": {spring_11},  # Mar 4 only, a day with classes
        "break_8@spring-2027": {0},  # Mar 4 to 7
        "break_11@postgrad-2027": {0},
    }


@pytest.mark.parametrize(
    ("limit", "slack", "nights"),
    [
        (600, 45, 5),  # both flights together stay below 24 hours, so they take at most two nights
        (700, 40, 5),
        (720, 1, 4),  # above them, one more
        (1440, 0, 4),
        (2880, 0, 4),
        (None, 0, 4),
    ],
)
def test_the_shortest_stay_leaves_room_for_the_nights_the_flights_can_take(
    limit: int | None, slack: int, nights: int
) -> None:
    rule = {"max_travel_minutes": limit, "return_slack_minutes": slack}
    ctx = make_ctx(NOW.date(), make_settings({"trips": {"break_8": rule}}))
    (window,) = _windows(make_trip("NCE:break_8@postgrad-2027", ctx=ctx), ctx)
    assert (window.nights_min, window.nights_max) == (nights, 9)


# ---- the latest take-off ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("zone", "minutes", "mar_13", "mar_14"),
    [
        # Clocks at home go forward on Mar 14, so that day ends an hour earlier than Mar 13 does.
        pytest.param("Atlantic/Reykjavik", 304, 23, 22, id="Reykjavik"),
        pytest.param("Europe/Paris", 451, 22, 21, id="Nice"),
        pytest.param("America/Lima", 401, 17, 16, id="Lima"),
        pytest.param("Asia/Kolkata", 808, 21, 20, id="Delhi"),
        pytest.param("Pacific/Funafuti", 808, 23, 23, id="Funafuti, a day ahead"),
        # A flight that lands at midnight lands on the next day.
        pytest.param("Atlantic/Reykjavik", 299, 23, 23, id="23:00 lands at 23:59 on Mar 14"),
        pytest.param("Atlantic/Reykjavik", 300, 23, 22, id="23:00 lands at 0:00"),
        pytest.param("Pacific/Pago_Pago", 1019, 1, 0, id="0:00 lands at 23:59"),
        pytest.param("Pacific/Pago_Pago", 1020, 0, None, id="0:00 lands at 0:00"),
    ],
)
def test_the_latest_take_off_that_lands_on_the_same_day(
    zone: str, minutes: int, mar_13: int | None, mar_14: int | None
) -> None:
    trip = replace(TYO, tz=zone, min_travel_minutes=minutes)
    assert [latest_take_off(trip, date(2027, 3, day)) for day in (13, 14)] == [mar_13, mar_14]


def test_a_day_at_home_ends_in_the_latest_time_zone_of_the_home_airports() -> None:
    trip = replace(TYO, tz="America/Lima", min_travel_minutes=401, home_zones=("America/New_York", "America/Chicago"))
    assert latest_take_off(trip, date(2027, 3, 14)) == 17


def test_the_latest_take_off_agrees_with_a_try_of_every_hour() -> None:
    rng = random.Random(7)
    zones = ("America/Lima", "Pacific/Honolulu", "Europe/Paris", "Africa/Cairo", "Asia/Kathmandu", "Pacific/Auckland")
    for zone in zones:
        for day in (date(2027, 3, 13), date(2027, 3, 14), date(2027, 3, 28), date(2027, 7, 16), date(2027, 11, 7)):
            for minutes in rng.sample(range(180, 1500), 20):
                hours = []
                for hour in range(24):
                    take_off = datetime.combine(day, time(hour), ZoneInfo(zone)).astimezone(UTC)
                    if (take_off + timedelta(minutes=minutes)).astimezone(HOME).date() <= day:
                        hours.append(hour)
                trip = replace(TYO, tz=zone, min_travel_minutes=minutes)
                assert latest_take_off(trip, day) == (max(hours) if hours else None), (zone, day, minutes)


# ---- follow-ups ------------------------------------------------------------------------------------

PARTS = planned_searches(WEEKEND, CTX)
ALL_WEEKENDS = _weekends("2026-12-24..2027-12-16")

FITS = make_offer(460)
OTHER_AREA = make_offer(430, home="DCA")  # out from JFK
OTHER_CITY = make_offer(432, dest="OSL")  # from JFK and back
SLOW_OUT = make_offer(440, minutes=(361, 375))
SLOW_BACK = make_offer(441, minutes=(345, 406))
WRONG_DAYS = make_offer(420, "2027-04-09", "2027-04-12")


def _answer(*offers: Offer, goes_on: int | None = None) -> SearchAnswer:
    """An answer with these offers. `goes_on` is the price of the next page: the list was full."""
    return SearchAnswer(offers, len(offers) if goes_on is None else 15, 0, 0, goes_on)


def _but(search: Search, **changes: int) -> Search:
    return replace(search, window=replace(search.window, **changes))


BY_AREA = [Search(area, ALL_WEEKENDS) for area in (NEW_YORK, PHILADELPHIA, WASHINGTON)]


def _next(trip: Trip, answers: list[Answered], *earlier: Offer, ctx: TripContext = CTX) -> list[Search]:
    """What follows these answers. `earlier` are the offers that fit in the rounds before."""
    fitting = [offer for _, answer in answers for offer in answer.offers if misfit(trip, offer, ctx) is None]
    return follow_ups(trip, answers, [*earlier, *fitting], ctx)


ONE_AREA = Search(NEW_YORK, ALL_WEEKENDS)

FOLLOW_UPS: dict[str, tuple[list[Answered], list[Search]]] = {
    # home areas
    "back into another home area": ([(PARTS[0], _answer(OTHER_AREA))], BY_AREA),
    "a flight to another city": ([(PARTS[0], _answer(OTHER_CITY))], BY_AREA),
    "areas replace the next pages": (
        [(PARTS[0], _answer(WRONG_DAYS, goes_on=450)), (PARTS[1], _answer(OTHER_AREA, goes_on=500))],
        BY_AREA,
    ),
    "areas replace a narrower search": ([(PARTS[0], _answer(SLOW_OUT)), (PARTS[1], _answer(OTHER_AREA))], BY_AREA),
    "areas and too slow in one answer": ([(PARTS[0], _answer(OTHER_AREA, SLOW_OUT, goes_on=500))], BY_AREA),
    "areas after a narrower search": (
        [(_but(PARTS[0], max_hours=6), _answer(OTHER_AREA)), (_but(PARTS[1], price_from=500), _answer())],
        BY_AREA,
    ),
    "another home area after a search of one area": ([(ONE_AREA, _answer(OTHER_AREA))], []),
    "another home area on a further page": ([(_but(PARTS[0], price_from=400), _answer(OTHER_AREA))], []),
    # too slow
    "flight out too slow": ([(PARTS[0], _answer(SLOW_OUT))], [_but(PARTS[0], max_hours=6)]),
    "flight home too slow": ([(PARTS[1], _answer(SLOW_BACK))], [_but(PARTS[1], max_hours=6)]),
    # the narrower search leaves out flights home of 6:01 to 6:45, which fit, so the full list goes on as well
    "too slow in a full list": (
        [(PARTS[0], _answer(SLOW_OUT, goes_on=500))],
        [_but(PARTS[0], max_hours=6), _but(PARTS[0], price_from=500)],
    ),
    "too slow from one area": ([(ONE_AREA, _answer(SLOW_OUT))], [_but(ONE_AREA, max_hours=6)]),
    "too slow with the limit": ([(_but(PARTS[0], max_hours=6), _answer(SLOW_BACK))], []),
    "too slow with the limit in a full list": (
        [(_but(PARTS[0], max_hours=6), _answer(SLOW_BACK, goes_on=500))],
        [_but(PARTS[0], max_hours=6, price_from=500)],
    ),
    "too slow on a further page": ([(_but(PARTS[0], price_from=400), _answer(SLOW_OUT))], []),
    # next page
    "wrong days in a full list": ([(PARTS[0], _answer(WRONG_DAYS, goes_on=500))], [_but(PARTS[0], price_from=500)]),
    "wrong days in a shorter list": ([(PARTS[0], _answer(WRONG_DAYS))], []),
    "hidden-city tickets only": ([(PARTS[0], _answer(goes_on=646))], [_but(PARTS[0], price_from=646)]),
    "a further page that is full": (
        [(_but(PARTS[0], price_from=400), _answer(OTHER_AREA, SLOW_OUT, WRONG_DAYS, goes_on=500))],
        [_but(PARTS[0], price_from=500)],
    ),
    "a full list from one area": (
        [(ONE_AREA, _answer(OTHER_AREA, goes_on=500))],
        [_but(ONE_AREA, price_from=500)],
    ),
    "no offers": ([(part, _answer()) for part in PARTS], []),
    # several searches
    "each search has its own follow-up": (
        list(zip(PARTS, (_answer(SLOW_OUT), _answer(WRONG_DAYS), _answer(WRONG_DAYS, goes_on=7), _answer(goes_on=9)))),
        [_but(PARTS[0], max_hours=6), _but(PARTS[2], price_from=7), _but(PARTS[3], price_from=9)],
    ),
}


@pytest.mark.parametrize(("answers", "expected"), FOLLOW_UPS.values(), ids=FOLLOW_UPS)
def test_the_answers_of_a_round_decide_what_follows(answers: list[Answered], expected: list[Search]) -> None:
    assert _next(WEEKEND, answers) == expected


# Once something fits, here for $460, a list is followed only when it can still lead to a cheaper trip: it is full, holds
# nothing that fits, and goes on below that price.
WHEN_SOMETHING_FITS: dict[str, tuple[SearchAnswer, list[Search]]] = {
    "a full list goes on below the price": (_answer(WRONG_DAYS, goes_on=459), [_but(PARTS[0], price_from=459)]),
    "a full list goes on at the price": (_answer(WRONG_DAYS, goes_on=460), []),
    "a list that held everything": (_answer(WRONG_DAYS, SLOW_OUT, OTHER_AREA), []),
    "too slow below the price": (
        _answer(SLOW_OUT, goes_on=450),
        [_but(PARTS[0], max_hours=6), _but(PARTS[0], price_from=450)],
    ),
    "too slow, and goes on above it": (_answer(SLOW_OUT, goes_on=500), []),
    "another home area below the price": (_answer(OTHER_AREA, goes_on=450), BY_AREA),
    "another home area, and goes on above it": (_answer(OTHER_AREA, goes_on=500), []),
    "a list with a trip that fits is done": (_answer(make_offer(445), goes_on=450), []),
}


@pytest.mark.parametrize(("answer", "expected"), WHEN_SOMETHING_FITS.values(), ids=WHEN_SOMETHING_FITS)
def test_when_something_fits_only_a_list_that_can_hold_a_cheaper_trip_is_followed(
    answer: SearchAnswer, expected: list[Search]
) -> None:
    assert _next(WEEKEND, [(PARTS[0], answer), (PARTS[1], _answer(WRONG_DAYS, FITS))]) == expected  # in the same round
    assert _next(WEEKEND, [(PARTS[0], answer)], FITS) == expected  # in an earlier one


@pytest.mark.parametrize(
    ("trip", "days", "window", "from_hour"),
    [
        # One search for all days and nights of the trip, however many were planned. Mar 4 is a class day; where it is
        # the only day to leave, the search begins at the first hour of the area.
        (TYO, ("2027-03-04", "2027-03-14"),
         _window("2027-03-04", "2027-03-13..2027-03-14", "1-10", max_hours=24), {NEW_YORK: 5, PHILADELPHIA: 5, WASHINGTON: 16}),
        (TRIPS["TYO:break_11@postgrad-2027"], ("2027-06-07", "2027-06-18"),
         _window("2027-05-17..2027-07-06", "2027-05-26..2027-07-16", "7-20", max_hours=24), {}),
        (NCE, ("2027-03-04", "2027-03-11"),
         _window("2027-03-04..2027-03-07", "2027-03-10..2027-03-14", "5-9", max_hours=11), {}),
    ],
    ids=["TYO in spring", "TYO after graduation", "NCE in spring"],
)
def test_the_search_of_one_home_area_covers_everything_that_can_fit(
    trip: Trip, days: tuple[str, str], window: SearchWindow, from_hour: dict[tuple[str, ...], int]
) -> None:
    other_area = make_offer(700, *days, dest=trip.airports[0], origin="DCA", home="EWR", minutes=(600, 645))
    assert _next(trip, [(search, _answer(other_area)) for search in planned_searches(trip, CTX)]) == [
        Search(area, replace(window, depart_hour_from=from_hour.get(area, 0)))
        for area in (NEW_YORK, PHILADELPHIA, WASHINGTON)
    ]


def test_the_search_for_slow_flights_goes_by_the_flight_home_and_its_follow_up_by_the_flight_out() -> None:
    ctx = make_ctx(NOW.date(), make_settings({"trips": {"return_slack_minutes": 90}}))
    trip = make_trip("REK:break_8@spring-2027", ctx=ctx)
    (search,) = planned_searches(trip, ctx)
    assert search.window.max_hours == 12  # 11 h 30 back
    slow = make_offer(700, "2027-03-04", "2027-03-11", minutes=(600, 691))
    assert _next(trip, [(search, _answer(slow))], ctx=ctx) == [_but(search, max_hours=10)]


def test_the_narrower_limit_of_a_break_is_10_hours_and_24_hours_each_way_need_none() -> None:
    (search,) = planned_searches(REK, CTX)
    slow = make_offer(700, "2027-03-04", "2027-03-11", minutes=(601, 645))
    assert _next(REK, [(search, _answer(slow))]) == [_but(search, max_hours=10)]
    first, _ = planned_searches(TYO, CTX)
    too_slow = make_offer(700, "2027-03-04", "2027-03-14", dest="NRT", minutes=(1440, 1441))
    assert misfit(TYO, too_slow, CTX) == "time"
    assert _next(TYO, [(first, _answer(too_slow, goes_on=800))]) == [_but(first, price_from=800)]
    assert _next(TYO, [(first, _answer(too_slow))]) == []


def test_a_full_list_goes_on_when_its_flights_leave_before_the_hour_of_their_airport() -> None:
    first, second = planned_searches(TYO, CTX)

    def at_4_30_pm(airport: str) -> Offer:  # on Mar 4, a class day
        times, minutes = ("16:30", "20:45", 1), (900, 900)
        return make_offer(700, "2027-03-04", "2027-03-14", dest="NRT", origin=airport, home=airport, out_times=times, minutes=minutes)

    assert [misfit(TYO, at_4_30_pm(code), CTX) for code in EVERYWHERE] == [None, None, None, "dates", "dates", None]
    answers = [(first, _answer(at_4_30_pm("IAD"), goes_on=900)), (second, _answer(at_4_30_pm("BWI")))]
    assert _next(TYO, answers) == [_but(first, price_from=900)]


def test_with_one_home_area_nothing_is_searched_by_area() -> None:
    ctx = make_ctx(NOW.date(), make_settings({"home_areas": [EVERYWHERE]}))
    trip = make_trip("REK:long_weekend", ctx=ctx)
    assert _next(trip, [(search, _answer(OTHER_CITY)) for search in planned_searches(trip, ctx)], ctx=ctx) == []


# ---- the text for the log --------------------------------------------------------------------------


def test_the_text_of_a_search_says_what_it_asks_for() -> None:
    everywhere = "EWR,JFK,PHL,IAD,BWI,DCA"
    assert str(PARTS[0]) == f"{everywhere} out 2026-12-24..2027-03-18 from 5:00, 2-3 nights, at most 7 h"
    no_limit = make_ctx(NOW.date(), make_settings(NO_LIMIT))
    first, second = planned_searches(make_trip("LIM:break_11@spring-2027", ctx=no_limit), no_limit)
    assert str(first) == f"{everywhere} out 2027-03-04 from 5:00, back 2027-03-14 until 16:59, 1-10 nights"
    assert str(second) == f"{everywhere} out 2027-03-04 from 5:00, back 2027-03-13, 1-10 nights"
    (search,) = planned_searches(NCE, CTX)
    assert str(_but(replace(search, origins=PHILADELPHIA), max_hours=10, price_from=653)) == (
        "PHL out 2027-03-04..2027-03-07, back 2027-03-10..2027-03-14, 5-9 nights, at most 10 h, from $653"
    )


# ---- nothing that fits is left out -----------------------------------------------------------------

WEDDING = {"id": "wedding", "name": "Wedding", "first_day": "2027-06-10", "last_day": "2027-06-12"}
FALL = {"id": "fall", "name": "Fall", "first_day": "2027-08-23", "last_day": "2027-12-20"}


def _shows(search: Search, offer: Offer) -> bool:
    """Whether the source lists this round trip in the answer to this search. It counts the return date at take-off,
    nights at the destination, and the limit on the travel time for each direction."""
    w, out, back = search.window, offer.outbound, offer.inbound
    leaves, lands, returns = (datetime.fromisoformat(text) for text in (out.departs, out.arrives, back.departs))
    return (
        {out.origin, back.dest} <= set(search.origins)
        and w.depart_from <= leaves.date() <= w.depart_to
        and w.depart_weekday in (None, leaves.weekday())
        and w.return_weekday in (None, returns.weekday())
        and w.depart_hour_from <= leaves.hour
        and (w.return_from is None or w.return_from <= returns.date())
        and (w.return_to is None or returns.date() <= w.return_to)
        and (w.return_hour_to is None or returns.hour <= w.return_hour_to)
        and w.nights_min <= (returns.date() - lands.date()).days <= w.nights_max
        and (w.max_hours is None or max(out.minutes, back.minutes) <= 60 * w.max_hours)
    )


def _random_offer(rng: random.Random, trip: Trip, ctx: TripContext) -> Offer:
    """A round trip as it could be sold: it leaves and comes home on the days of an option of the trip, its travel
    times lie between the fastest possible flight and the limit (40 hours without one), and its local times agree."""
    city, fastest = ZoneInfo(trip.tz or ""), trip.min_travel_minutes
    out, back = (
        rng.choice((fastest, limit, rng.randint(fastest, limit)))
        for limit in (trip.max_travel_minutes or 2400, trip.return_max_travel_minutes or 2400)
    )
    leaves, lands = (
        datetime.combine(day, rng.choice((time(0), time(5), time(23, 59), time(rng.randrange(24)))), HOME)
        for day in rng.choice(slot_options(trip.slot, ctx))
    )

    def local(moment: datetime, zone: ZoneInfo, later: int = 0) -> str:
        return (moment.astimezone(UTC) + timedelta(minutes=later)).astimezone(zone).isoformat()[:16]

    there, returns = local(leaves, city, out), local(lands, city, -back)
    area = rng.choice(ctx.home_areas)
    return Offer(
        price_usd=500,
        outbound=make_flight(rng.choice(area), rng.choice(trip.airports), local(leaves, HOME), there, out),
        inbound=make_flight(rng.choice(trip.airports), rng.choice(area), returns, local(lands, HOME), back),
        bags=None,
        link=None,
    )


def _is_looked_for(trip: Trip, offer: Offer, ctx: TripContext) -> bool:
    """Whether the searches are meant to find it. They give up flights without a limit that take more than three nights
    off the trip, and flights home that take off, by the calendar of the city, two days before the first possible
    return or after the last one (a flight over the date line can land the day before it takes off)."""
    returns = [ret for _, ret in slot_options(trip.slot, ctx)]
    leaves, lands, takes_off, home = (
        date.fromisoformat(text[:10])
        for text in (offer.outbound.departs, offer.outbound.arrives, offer.inbound.departs, offer.inbound.arrives)
    )
    nights_lost = (home - leaves).days - (takes_off - lands).days
    return (
        misfit(trip, offer, ctx) is None
        and (nights_lost <= 3 or trip.max_travel_minutes is not None)
        and min(returns) - timedelta(days=1) <= takes_off <= max(returns)
    )


@pytest.mark.parametrize(
    ("today", "settings"),
    [
        ("2026-12-22", {}),
        ("2026-12-22", NO_LIMIT),
        ("2026-12-23", {"trips": {"first_day_from_hour": 17, "break_8": {"max_travel_minutes": 900}}}),
        ("2027-02-20", {"trips": {"class_day_from_hour": {**dict.fromkeys(EVERYWHERE, 12), "BWI": 4}}}),
        # the last Thursdays of the year have classes, the ones before them do not
        ("2026-12-23", {"calendar": {"terms": [FALL]}, "trips": {"class_day_from_hour": dict.fromkeys(EVERYWHERE, 12)}}),
        ("2027-05-20", {"calendar": {"blackouts": [WEDDING]}, "home_areas": [EVERYWHERE]}),
        ("2027-07-04", {}),
        ("2027-07-05", {}),
        ("2027-07-08", {}),
    ],
)
def test_whatever_fits_a_trip_gets_through_exactly_one_planned_search(today: str, settings: dict[str, Any]) -> None:
    ctx = make_ctx(date.fromisoformat(today), make_settings(settings))
    rng = random.Random(today)
    for trip in trip_universe(small_catalog(), ctx):
        searches = planned_searches(trip, ctx)
        by_area = {area: Search(area, whole_window(trip, area, ctx)) for area in ctx.home_areas}
        departs = [depart for depart, _ in slot_options(trip.slot, ctx)]
        for window in (search.window for search in (*searches, *by_area.values())):
            assert ctx.first_depart <= min(departs) <= window.depart_from <= window.depart_to <= max(departs)
        used = set()
        for _ in range(200):
            offer = _random_offer(rng, trip, ctx)
            if _is_looked_for(trip, offer, ctx):
                shown_by = [search for search in searches if _shows(search, offer)]
                assert len(shown_by) == 1, offer
                used.update(shown_by)
                (area,) = (area for area in ctx.home_areas if offer.outbound.origin in area)
                assert _shows(by_area[area], offer)  # the search of one home area shows it too
        assert used == set(searches)  # no search is in vain
