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
         [_window("2027-05-17..2027-07-06", "2027-05-26..2027-07-16", "7-9"),
          _window("2027-05-17..2027-07-06", "2027-05-26..2027-07-16", "10-20")]),
        ("FUN:break_11@postgrad-2027", "2027-07-04",
         [_window("2027-07-05..2027-07-06", "2027-07-14..2027-07-16", "7-9"),
          _window("2027-07-05..2027-07-06", "2027-07-14..2027-07-16", "10-11")]),
        # the last possible trip, Jul 6 to 16 or Jul 9 to 16: one search per day on which the flight home takes off
        ("REK:break_11@postgrad-2027", "2027-07-05",
         [_window("2027-07-06", "2027-07-16", "1-10", return_hour_to=22), _window("2027-07-06", "2027-07-15", "1-10")]),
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
        _window("2027-03-04", "2027-03-14", "1-10", depart_hour_from=5, **until),
        _window("2027-03-04", "2027-03-13", "1-10", depart_hour_from=5),
    ]


def test_a_city_from_which_no_flight_lands_on_the_same_day_gets_one_search() -> None:
    trip = replace(TYO, tz="Pacific/Pago_Pago", min_travel_minutes=1080)
    assert _windows(trip) == [_window("2027-03-04", "2027-03-13", "1-10", depart_hour_from=5)]


@pytest.mark.parametrize("hour", [0, 5, 17])
def test_a_window_begins_at_the_first_hour_of_a_class_day_when_it_holds_no_other_day(hour: int) -> None:
    ctx = make_ctx(NOW.date(), make_settings({"trips": {"first_day_from_hour": hour}}))
    first_hours = {
        slot: {window.depart_hour_from for window in _windows(make_trip(f"REK:{slot}", ctx=ctx), ctx)}
        for slot in ("long_weekend", "break_11@spring-2027", "break_8@spring-2027", "break_11@postgrad-2027")
    }
    assert first_hours == {
        "long_weekend": {hour},
        "break_11@spring-2027": {hour},  # Mar 4 only
        "break_8@spring-2027": {0},  # Mar 4 to 7
        "break_11@postgrad-2027": {0},
    }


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
OTHER_AREA_TOO = make_offer(431, origin="PHL", home="EWR")
OTHER_CITY = make_offer(432, dest="OSL")  # from JFK and back
SLOW_OUT = make_offer(440, minutes=(361, 375))
SLOW_BACK = make_offer(441, minutes=(345, 406))
WRONG_DAYS = make_offer(420, "2027-04-09", "2027-04-12")


def _answer(*offers: Offer, goes_on: int | None = None) -> SearchAnswer:
    """An answer with these offers. `goes_on` is the price of the next page: the list was full."""
    return SearchAnswer(offers, len(offers) if goes_on is None else 15, 0, 0, goes_on)


def _but(search: Search, **changes: int) -> Search:
    return replace(search, window=replace(search.window, **changes))


def _areas(*areas: tuple[str, ...]) -> list[Search]:
    return [Search(area, ALL_WEEKENDS) for area in areas]


ONE_AREA = Search(NEW_YORK, ALL_WEEKENDS)

FOLLOW_UPS: dict[str, tuple[list[tuple[Search, SearchAnswer]], list[Search]]] = {
    # home areas
    "back into another home area": ([(PARTS[0], _answer(OTHER_AREA))], _areas(NEW_YORK, WASHINGTON)),
    "areas of all answers": (
        [(PARTS[0], _answer(OTHER_AREA)), (PARTS[1], _answer(OTHER_AREA_TOO))],
        _areas(NEW_YORK, PHILADELPHIA, WASHINGTON),
    ),
    "a flight to another city": ([(PARTS[0], _answer(OTHER_CITY))], _areas(NEW_YORK)),
    "areas replace the next pages": (
        [(PARTS[0], _answer(OTHER_AREA, goes_on=500)), (PARTS[1], _answer(WRONG_DAYS, goes_on=450))],
        _areas(NEW_YORK, WASHINGTON),
    ),
    "areas replace a narrower search": (
        [(PARTS[0], _answer(OTHER_AREA)), (PARTS[1], _answer(SLOW_OUT))],
        _areas(NEW_YORK, WASHINGTON),
    ),
    "areas and too slow in one answer": (
        [(PARTS[0], _answer(OTHER_AREA, SLOW_OUT, goes_on=500))],
        _areas(NEW_YORK, WASHINGTON),
    ),
    "areas after a narrower search": (
        [(_but(PARTS[0], max_hours=6), _answer(OTHER_AREA)), (_but(PARTS[1], price_from=500), _answer())],
        _areas(NEW_YORK, WASHINGTON),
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
    "one answer holds an offer that fits": (
        [(PARTS[0], _answer(OTHER_AREA, SLOW_OUT, goes_on=500)), (PARTS[1], _answer(WRONG_DAYS, FITS))],
        [],
    ),
}


@pytest.mark.parametrize(("answers", "expected"), FOLLOW_UPS.values(), ids=FOLLOW_UPS)
def test_the_answers_of_a_round_decide_what_follows(
    answers: list[tuple[Search, SearchAnswer]], expected: list[Search]
) -> None:
    assert follow_ups(WEEKEND, answers, CTX) == expected


@pytest.mark.parametrize(
    ("trip", "days", "window"),
    [
        # where a trip has two planned searches, one search for both days of the flight home or all nights
        (TYO, ("2027-03-04", "2027-03-14"),
         _window("2027-03-04", "2027-03-13..2027-03-14", "1-10", depart_hour_from=5)),
        (TRIPS["TYO:break_11@postgrad-2027"], ("2027-06-07", "2027-06-18"),
         _window("2027-05-17..2027-07-06", "2027-05-26..2027-07-16", "7-20")),
        (NCE, ("2027-03-04", "2027-03-11"),
         _window("2027-03-04..2027-03-07", "2027-03-10..2027-03-14", "5-9", max_hours=11)),
    ],
    ids=["TYO in spring", "TYO after graduation", "NCE in spring"],
)
def test_the_search_of_one_home_area_covers_everything_that_can_fit(
    trip: Trip, days: tuple[str, str], window: SearchWindow
) -> None:
    other_area = make_offer(700, *days, dest=trip.airports[0], origin="BWI", home="PHL", minutes=(600, 645))
    answers = [(search, _answer(other_area)) for search in planned_searches(trip, CTX)]
    found = follow_ups(trip, answers, CTX)
    assert found[:2] == [Search(PHILADELPHIA, window), Search(WASHINGTON, window)]
    # a break with one possible day of the return and no limit also gets flights home that land two days later
    two_days = Search(EVERYWHERE, _window("2027-03-04", "2027-03-12", "1-10", depart_hour_from=5))
    assert found[2:] == ([two_days] if trip is TYO else [])


def test_flights_home_that_land_two_days_later_are_searched_once_and_only_when_nothing_fits() -> None:
    planned = planned_searches(TYO, CTX)
    fits = make_offer(700, "2027-03-04", "2027-03-14", dest=TYO.airports[0], minutes=(900, 900))
    assert follow_ups(TYO, [(planned[0], _answer(fits)), (planned[1], _answer())], CTX) == []
    (two_days,) = follow_ups(TYO, [(search, _answer()) for search in planned], CTX)
    assert two_days == Search(EVERYWHERE, _window("2027-03-04", "2027-03-12", "1-10", depart_hour_from=5))
    assert follow_ups(TYO, [(two_days, _answer())], CTX) == []


def test_the_search_for_a_way_home_of_two_days_is_repeated_by_home_area_with_its_own_days() -> None:
    planned = planned_searches(TYO, CTX)
    (two_days,) = follow_ups(TYO, [(search, _answer()) for search in planned], CTX)
    by_area = [replace(two_days, origins=area) for area in (NEW_YORK, PHILADELPHIA)]
    other_area = make_offer(700, "2027-03-04", "2027-03-14", dest=TYO.airports[0], home="PHL")  # out from JFK
    assert follow_ups(TYO, [(two_days, _answer(other_area, goes_on=900))], CTX) == by_area
    assert follow_ups(TYO, [(search, _answer(other_area)) for search in by_area], CTX) == []

    # In its round are also the area searches that the planned ones led to: they go on as usual.
    first, second = planned
    whole = replace(first.window, return_from=second.window.return_from, return_hour_to=None)
    area_search = Search(WASHINGTON, whole)
    assert follow_ups(TYO, [(area_search, _answer(goes_on=950)), (two_days, _answer(other_area))], CTX) == [
        _but(area_search, price_from=950),
        *by_area,
    ]


def test_the_search_for_slow_flights_goes_by_the_flight_home_and_its_follow_up_by_the_flight_out() -> None:
    ctx = make_ctx(NOW.date(), make_settings({"trips": {"return_slack_minutes": 90}}))
    trip = make_trip("REK:break_8@spring-2027", ctx=ctx)
    (search,) = planned_searches(trip, ctx)
    assert search.window.max_hours == 12  # 11 h 30 back
    slow = make_offer(700, "2027-03-04", "2027-03-11", minutes=(600, 691))
    assert follow_ups(trip, [(search, _answer(slow))], ctx) == [_but(search, max_hours=10)]


def test_the_narrower_limit_of_a_break_is_10_hours_and_no_flight_of_a_long_trip_is_too_slow() -> None:
    (search,) = planned_searches(REK, CTX)
    slow = make_offer(700, "2027-03-04", "2027-03-11", minutes=(601, 645))
    assert follow_ups(REK, [(search, _answer(slow))], CTX) == [_but(search, max_hours=10)]
    first, _ = planned_searches(TYO, CTX)
    a_day_late = make_offer(700, "2027-03-04", "2027-03-15", dest="NRT", minutes=(2900, 2900))
    assert follow_ups(TYO, [(first, _answer(a_day_late, goes_on=800))], CTX) == [_but(first, price_from=800)]


def test_with_one_home_area_nothing_is_searched_by_area() -> None:
    ctx = make_ctx(NOW.date(), make_settings({"home_areas": [EVERYWHERE]}))
    trip = make_trip("REK:long_weekend", ctx=ctx)
    assert follow_ups(trip, [(search, _answer(OTHER_CITY)) for search in planned_searches(trip, ctx)], ctx) == []


# ---- the text for the log --------------------------------------------------------------------------


def test_the_text_of_a_search_says_what_it_asks_for() -> None:
    everywhere = "EWR,JFK,PHL,IAD,BWI,DCA"
    assert str(PARTS[0]) == f"{everywhere} out 2026-12-24..2027-03-18 from 5:00, 2-3 nights, at most 7 h"
    first, second = planned_searches(TRIPS["LIM:break_11@spring-2027"], CTX)
    assert str(first) == f"{everywhere} out 2027-03-04 from 5:00, back 2027-03-14 until 16:59, 1-10 nights"
    assert str(second) == f"{everywhere} out 2027-03-04 from 5:00, back 2027-03-13, 1-10 nights"
    (search,) = planned_searches(NCE, CTX)
    assert str(_but(replace(search, origins=PHILADELPHIA), max_hours=10, price_from=653)) == (
        "PHL out 2027-03-04..2027-03-07, back 2027-03-10..2027-03-14, 5-9 nights, at most 10 h, from $653"
    )


# ---- nothing that fits is left out -----------------------------------------------------------------

WEDDING = {"id": "wedding", "name": "Wedding", "first_day": "2027-06-10", "last_day": "2027-06-12"}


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
    """Whether the searches are meant to find it. They give up flights that take more than two nights off the trip
    (three without a limit), and flights home that take off, by the calendar of the city, two days before the first
    possible return or after the last one (a flight over the date line can land the day before it takes off)."""
    returns = [ret for _, ret in slot_options(trip.slot, ctx)]
    leaves, lands, takes_off, home = (
        date.fromisoformat(text[:10])
        for text in (offer.outbound.departs, offer.outbound.arrives, offer.inbound.departs, offer.inbound.arrives)
    )
    nights_lost = (home - leaves).days - (takes_off - lands).days
    return (
        misfit(trip, offer, ctx) is None
        and nights_lost <= (3 if trip.max_travel_minutes is None else 2)
        and min(returns) - timedelta(days=1) <= takes_off <= max(returns)
    )


@pytest.mark.parametrize(
    ("today", "settings"),
    [
        ("2026-12-22", {}),
        ("2027-02-20", {"trips": {"first_day_from_hour": 17}}),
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
        searches, whole = planned_searches(trip, ctx), whole_window(trip, ctx)
        departs = [depart for depart, _ in slot_options(trip.slot, ctx)]
        for window in (*(search.window for search in searches), whole):
            assert ctx.first_depart <= min(departs) <= window.depart_from <= window.depart_to <= max(departs)
        used = set()
        for _ in range(200):
            offer = _random_offer(rng, trip, ctx)
            if _is_looked_for(trip, offer, ctx):
                shown_by = [search for search in searches if _shows(search, offer)]
                assert len(shown_by) == 1, offer
                used.update(shown_by)
                (area,) = (area for area in ctx.home_areas if offer.outbound.origin in area)
                assert _shows(Search(area, whole), offer)  # the search of one home area shows it too
        assert used == set(searches)  # no search is in vain
