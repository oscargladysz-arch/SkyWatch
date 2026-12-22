"""The calendar, slots and options, what an offer must fulfil, eligibility, the trip universe, the query of a trip and
the labels (ARCHITECTURE.md §5.1, §5.2). How the settings become a calendar and trip rules is in test_config.py.

The reference date is 2026-12-08 (TODAY), a Tuesday; no test reads the clock. The counts of the real catalog (15 / 55 /
119 eligible cities, 363 trips) are pinned here. The small catalog and `make_trip` of fixtures/core.py are tested too.
"""

from __future__ import annotations

import json
import os
import random
import re
import subprocess
import sys
from collections import Counter
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from typing import Any

import pytest

from skywatch.catalog import catalog_from_dict, load_catalog
from skywatch.models import TRIP_TYPES, Offer
from skywatch.paths import ROOT, TARGETS_PATH
from skywatch.trips import (
    BreakRule,
    Calendar,
    LongWeekendRule,
    Slot,
    TripContext,
    TripRules,
    Window,
    active_slots,
    all_slots,
    city_facts,
    eligible_trip_types,
    first_hour,
    is_option,
    min_travel_minutes,
    misfit,
    nearest_origin_km,
    parse_slot_id,
    slot_id,
    slot_label,
    slot_options,
    trip_type_label,
    trip_universe,
)
from tests.fixtures.core import TODAY, make_ctx, make_offer, make_settings, make_trip, small_catalog, small_catalog_doc

D = date.fromisoformat
WEEKEND, SPRING_8, SPRING_11, SUMMER_8, SUMMER_11 = SLOT_IDS = (
    "long_weekend",
    "break_8@spring-2027",
    "break_11@spring-2027",
    "break_8@postgrad-2027",
    "break_11@postgrad-2027",
)
BREAK_8 = (SPRING_8, SUMMER_8)
# Their long weekends touch fall finals, spring finals and commencement weekend.
BLACKOUT_THURSDAYS = tuple(D(d) for d in ("2026-12-10", "2026-12-17", "2027-04-29", "2027-05-06", "2027-05-13"))
LONG_WEEKEND_CITIES = frozenset("UIO PBM BZE SAL PTY HAV MBJ ANU BGI DOM GND SKB SLU SVD REK".split())
SELF_TRANSFER_CITIES = frozenset("BWN PBH VLI MTS HAH MSU HIR DIL INU MAJ PNI TBU TRW FUN BZV".split())


def context(overrides: dict[str, Any] | None = None, today: date | str = TODAY) -> TripContext:
    return make_ctx(D(str(today)), make_settings(overrides))


def days_between(first: date, last: date) -> list[date]:
    """Every day from first to last, both included."""
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


CTX = context()
CATALOG = load_catalog()
SLOTS = {s.id: s for s in all_slots(CTX)}


# ---- calendar and context ------------------------------------------------------------------------


def test_a_calendar_sorts_its_windows_and_finds_a_break_by_id() -> None:
    early = Window("b", "Early", D("2027-01-01"), D("2027-01-02"))
    same_day = Window("a", "Same day", D("2027-01-01"), D("2027-01-05"))
    late = Window("c", "Late", D("2027-05-01"), D("2027-05-02"))
    calendar = Calendar(name="Test", breaks=(late, early), blackouts=(late, early, same_day))
    assert (calendar.breaks, calendar.blackouts) == ((early, late), (same_day, early, late))
    assert calendar.break_window("c") == late
    with pytest.raises(KeyError):
        calendar.break_window("a")  # a blackout, not a break


def test_the_context_takes_its_rules_from_the_settings() -> None:
    settings = make_settings()
    assert CTX == TripContext(
        TODAY,
        settings.calendar,
        settings.trips,
        horizon_days=365,
        min_lead_days=1,
        home_areas=(("EWR", "JFK"), ("PHL",), ("IAD", "BWI", "DCA")),
        self_transfer=SELF_TRANSFER_CITIES,
    )
    assert (CTX.first_depart, CTX.last_return) == (D("2026-12-09"), D("2027-12-08"))
    assert context({"search": {"min_lead_days": 0}}).first_depart == TODAY


# ---- slot ids, slots and slot order ----------------------------------------------------------------


def test_a_slot_id_joins_the_trip_type_and_the_break() -> None:
    parts: list[tuple[Any, str | None]] = [("long_weekend", None), ("break_8", "spring-2027"), ("break_11", "a1")]
    names = ["long_weekend", "break_8@spring-2027", "break_11@a1"]
    assert [slot_id(*part) for part in parts] == names
    assert [parse_slot_id(name) for name in names] == parts


@pytest.mark.parametrize(
    ("trip_type", "break_id"),
    [("long_weekend", "spring-2027"), ("break_8", None), ("break_11", ""), ("break_8", "Spring-2027")]
    + [("break_8", "spring-2027\n"), ("weekend", None), ("weekend", "spring-2027")],
)
def test_slot_id_refuses_a_break_that_does_not_fit_the_trip_type(trip_type: Any, break_id: str | None) -> None:
    with pytest.raises(ValueError, match="does not fit trip type"):
        slot_id(trip_type, break_id)


@pytest.mark.parametrize(
    "text",
    ["", "weekend", "LONG_WEEKEND", " long_weekend", "long_weekend@spring-2027", "break_8", "break_8@"]
    + ["break_8@Spring", "break_8@spring-2027@x", "break_9@spring-2027", "REK:long_weekend"],
)
def test_parse_slot_id_refuses_any_text_that_slot_id_cannot_give(text: str) -> None:
    with pytest.raises(ValueError, match="not a slot id"):
        parse_slot_id(text)


def test_all_slots_in_slot_order_on_the_reference_date() -> None:
    assert all_slots(CTX) == [
        Slot("long_weekend", "long_weekend", None, 0),
        Slot("break_8@spring-2027", "break_8", "spring-2027", 1),
        Slot("break_11@spring-2027", "break_11", "spring-2027", 2),
        Slot("break_8@postgrad-2027", "break_8", "postgrad-2027", 3),
        Slot("break_11@postgrad-2027", "break_11", "postgrad-2027", 4),
    ]


def test_slot_order_follows_the_breaks_by_first_day_and_skips_slots_that_do_not_exist() -> None:
    late = Window("late", "Late", D("2027-06-01"), D("2027-06-08"))  # 8 days: break_8 only
    early = Window("early", "Early", D("2027-02-01"), D("2027-02-11"))  # 11 days: both break types
    short = Window("short", "Short", D("2027-04-01"), D("2027-04-07"))  # 7 days: no break trip
    ctx = replace(CTX, calendar=Calendar(name="Test", breaks=(late, early, short)))
    expected = [("long_weekend", 0), ("break_8@early", 1), ("break_11@early", 2), ("break_8@late", 3)]
    assert [(s.id, s.order) for s in all_slots(ctx)] == expected
    rules = replace(ctx.rules, long_weekend=LongWeekendRule(enabled=False), break_8=BreakRule(False, 8, 10, 600))
    assert [(s.id, s.order) for s in all_slots(replace(ctx, rules=rules))] == [("break_11@early", 0)]


@pytest.mark.parametrize(
    ("today", "active"),
    [
        ("2026-12-08", SLOT_IDS),
        ("2027-03-03", SLOT_IDS),
        ("2027-03-04", (WEEKEND, SPRING_8, SUMMER_8, SUMMER_11)),
        ("2027-03-06", (WEEKEND, SPRING_8, SUMMER_8, SUMMER_11)),
        ("2027-03-07", (WEEKEND, SUMMER_8, SUMMER_11)),
        ("2027-07-05", (WEEKEND, SUMMER_8, SUMMER_11)),
        ("2027-07-06", (WEEKEND, SUMMER_8)),
        ("2027-07-08", (WEEKEND, SUMMER_8)),
        ("2027-07-09", (WEEKEND,)),
    ],
)
def test_a_slot_is_active_until_its_last_option_has_departed(today: str, active: tuple[str, ...]) -> None:
    # The last options depart on March 4 (break_11), March 7 (break_8), July 6 and July 9; the lead time is 1 day.
    ctx = context(today=today)
    assert active_slots(ctx) == [SLOTS[name] for name in active]  # each keeps its place in slot order
    assert all_slots(ctx) == all_slots(CTX)


# ---- options and the first hour of a class day -----------------------------------------------------


@pytest.mark.parametrize(
    ("slot", "depart", "ret", "allowed"),
    [
        (WEEKEND, "2027-06-03", "2027-06-06", True),
        (WEEKEND, "2027-06-04", "2027-06-07", False),  # a Friday
        (WEEKEND, "2026-12-10", "2026-12-13", False),  # comes home during fall finals
        (WEEKEND, "2026-12-17", "2026-12-20", False),  # leaves on their last day
        (WEEKEND, "2027-12-02", "2027-12-05", True),
        (WEEKEND, "2027-12-09", "2027-12-12", False),  # after the horizon, 2027-12-08
        (SPRING_8, "2027-03-05", "2027-03-11", False),  # 7 days
        (SPRING_8, "2027-03-04", "2027-03-11", True),  # 8 days, from the first day on
        (SPRING_8, "2027-03-05", "2027-03-14", True),  # 10 days, home on the last day
        (SPRING_8, "2027-03-04", "2027-03-14", False),  # 11 days
        (SPRING_11, "2027-03-04", "2027-03-14", True),  # 11 days, the whole break
        (SPRING_11, "2027-03-04", "2027-03-13", False),  # 10 days
        (SUMMER_11, "2027-06-26", "2027-07-16", True),  # 21 days
        (SUMMER_11, "2027-06-25", "2027-07-16", False),  # 22 days
        (SUMMER_8, "2027-05-17", "2027-05-24", True),  # the day after commencement weekend
    ],
)
def test_an_option_follows_the_trip_rule_the_break_the_blackouts_and_the_horizon(
    slot: str, depart: str, ret: str, allowed: bool
) -> None:
    assert is_option(SLOTS[slot], D(depart), D(ret), CTX) is allowed


def test_the_number_of_options_per_slot() -> None:
    def counts(day: str) -> list[int]:
        return [len(slot_options(SLOTS[name], context(today=day))) for name in SLOT_IDS]

    assert counts("2026-12-08") == [47, 9, 1, 159, 506]
    assert counts("2026-12-22") == [49, 9, 1, 159, 506]


def test_the_long_weekend_options_are_all_thursdays_outside_the_blackouts() -> None:
    options = slot_options(SLOTS[WEEKEND], CTX)
    assert all(ret == depart + timedelta(days=3) for depart, ret in options)
    thursdays = [D("2026-12-10") + timedelta(weeks=n) for n in range(52)]  # up to 2027-12-02
    assert [depart for depart, _ in options] == [d for d in thursdays if d not in BLACKOUT_THURSDAYS]


def test_the_options_of_spring_break_shrink_as_the_days_pass() -> None:
    march = [("04", "11"), ("04", "12"), ("04", "13"), ("05", "12"), ("05", "13"), ("05", "14")]
    march += [("06", "13"), ("06", "14"), ("07", "14")]
    options = tuple((D(f"2027-03-{depart}"), D(f"2027-03-{ret}")) for depart, ret in march)
    assert slot_options(SLOTS[SPRING_8], CTX) == options
    assert slot_options(SLOTS[SPRING_11], CTX) == ((D("2027-03-04"), D("2027-03-14")),)
    assert slot_options(SLOTS[SPRING_8], context(today="2027-03-05")) == options[-3:]
    assert slot_options(SLOTS[SPRING_11], context(today="2027-03-05")) == ()


def reference_options(slot: Slot, ctx: TripContext) -> list[tuple[date, date]]:
    """Every pair of days between the lead time and the horizon, checked day by day."""
    closed_days = {day for b in ctx.calendar.blackouts for day in days_between(b.first_day, b.last_day)}
    days = days_between(ctx.today + timedelta(days=ctx.min_lead_days), ctx.today + timedelta(days=ctx.horizon_days))
    found = []
    for depart in days:
        for ret in days:
            trip = days_between(depart, ret)
            if not trip or closed_days.intersection(trip):
                continue
            if slot.trip_type == "long_weekend":
                weekend = ctx.rules.long_weekend
                fits = depart.weekday() == weekend.depart_weekday and len(trip) == weekend.nights + 1
            else:
                rule = ctx.rules.break_8 if slot.trip_type == "break_8" else ctx.rules.break_11
                window = next(b for b in ctx.calendar.breaks if b.id == slot.break_id)
                in_break = set(trip) <= set(days_between(window.first_day, window.last_day))
                fits = in_break and len(trip) in range(rule.days_min, rule.days_max + 1)
            if fits:
                found.append((depart, ret))
    return found


def test_the_options_agree_with_a_check_day_by_day_for_random_calendars() -> None:
    total = 0
    for seed in range(40):
        rng = random.Random(seed)

        def window(name: str, longest: int) -> Window:
            first = TODAY + timedelta(days=rng.randrange(35))
            return Window(name, name, first, first + timedelta(days=rng.randrange(longest)))

        blackouts = tuple(window(f"closed-{n}", 4) for n in range(rng.randrange(4)))
        shortest = rng.randrange(1, 9)
        rules = TripRules(
            long_weekend=LongWeekendRule(True, rng.randrange(7), rng.randrange(1, 7), 360),
            break_8=BreakRule(True, shortest, shortest + rng.randrange(4), 600),
            break_11=BreakRule(True, shortest + 2, shortest + 2 + rng.randrange(9), None),
        )
        calendar = Calendar("Random", (window("open", 25),), blackouts)
        limits = {"horizon_days": rng.randrange(10, 45), "min_lead_days": rng.randrange(4)}
        ctx = replace(CTX, calendar=calendar, rules=rules, **limits)
        for slot in all_slots(ctx):
            expected = reference_options(slot, ctx)
            total += len(expected)
            assert list(slot_options(slot, ctx)) == expected, f"seed {seed}, {slot.id}"
            assert (slot in active_slots(ctx)) is bool(expected), f"seed {seed}, {slot.id}"
    assert total > 1000


def test_the_first_hour_holds_on_the_first_day_of_a_long_weekend_and_of_a_break() -> None:
    assert first_hour(SLOTS[WEEKEND], D("2027-05-20"), CTX) == 5
    assert [first_hour(SLOTS[SPRING_8], D(d), CTX) for d in ("2027-03-04", "2027-03-05")] == [5, 0]
    # May 20 is a Thursday, on which a long weekend starts, but not the first day of this break.
    assert [first_hour(SLOTS[SUMMER_11], D(d), CTX) for d in ("2027-05-17", "2027-05-20")] == [5, 0]


# ---- what an offer must fulfil ---------------------------------------------------------------------
# The offer of make_offer() fits REK:long_weekend: New York to Keflavik and back, Thursday 2027-04-08 23:10 to
# Sunday 2027-04-11 22:05, 345 and 375 minutes.


def reason(trip: str, ctx: TripContext = CTX, **offer: Any) -> str | None:
    return misfit(make_trip(trip), make_offer(**offer), ctx)


def test_a_trip_ends_in_the_home_area_it_starts_in() -> None:
    fits = "EWR-EWR JFK-EWR EWR-JFK PHL-PHL IAD-DCA DCA-BWI BWI-IAD".split()
    others = "JFK-DCA EWR-PHL PHL-JFK BWI-PHL DCA-EWR HPN-HPN HPN-JFK JFK-HPN".split()  # HPN is no home airport
    found = {ends: reason("REK:long_weekend", origin=ends[:3], home=ends[4:]) for ends in fits + others}
    assert found == {**dict.fromkeys(fits), **dict.fromkeys(others, "airport")}


def test_the_home_areas_come_from_the_settings() -> None:
    alone = context({"home_areas": None})  # every airport is an area of its own
    assert reason("REK:long_weekend", alone, origin="JFK", home="EWR") == "airport"
    assert reason("REK:long_weekend", alone, origin="JFK", home="JFK") is None
    together = context({"home_areas": [["EWR", "JFK", "PHL", "IAD", "BWI", "DCA"]]})
    assert reason("REK:long_weekend", together, origin="JFK", home="DCA") is None


def test_a_trip_uses_airports_of_the_city_not_always_the_same_one() -> None:
    def ends(landing: str, take_off: str) -> str | None:
        return reason("REK:long_weekend", dest=landing, leave_from=take_off)

    assert [ends("KEF", "KEF"), ends("KEF", "RKV"), ends("RKV", "KEF")] == [None, None, None]
    assert [ends("AEY", "AEY"), ends("AEY", "KEF"), ends("KEF", "AEY")] == ["airport"] * 3


@pytest.mark.parametrize(
    ("offer", "expected"),
    [
        pytest.param({}, None, id="the default offer"),
        pytest.param({"depart": "2027-04-07"}, "dates", id="leaves on Wednesday evening"),
        pytest.param({"depart": "2027-04-09"}, "dates", id="leaves on Friday"),
        pytest.param({"depart": "2027-04-09", "back": "2027-04-12"}, "dates", id="Friday to Monday"),
        pytest.param({"back": "2027-04-10"}, "dates", id="home on Saturday"),
        pytest.param({"depart": "2027-04-29", "back": "2027-05-02"}, "dates", id="into spring finals"),
        pytest.param({"depart": "2027-05-20", "back": "2027-05-23"}, None, id="after commencement"),
        pytest.param({"back_times": ("21:50", "23:59", 0)}, None, id="lands on Sunday at 23:59"),
        pytest.param({"back": "2027-04-12", "back_times": ("21:55", "00:05", 1)}, "dates", id="lands on Monday, 00:05"),
        pytest.param({"back_times": ("23:55", "02:10", 1)}, "dates", id="takes off on Saturday, lands on Sunday"),
        pytest.param({"back_times": ("00:05", "02:20", 0)}, None, id="takes off on Sunday at 00:05"),
        pytest.param({"back_times": ("00:20", "23:40", -1)}, "dates", id="takes off on Monday, lands on Sunday"),
        pytest.param({"out_times": ("00:05", "09:50", 0)}, "dates", id="leaves at 00:05"),
        pytest.param({"out_times": ("04:59", "14:44", 0)}, "dates", id="leaves at 04:59"),
        pytest.param({"out_times": ("05:00", "14:45", 0)}, None, id="leaves at 05:00"),
        pytest.param({"out_times": ("23:59", "09:44", 1)}, None, id="leaves at 23:59"),
        pytest.param({"minutes": (360, 405)}, None, id="360 minutes out, 405 back"),
        pytest.param({"minutes": (361, 405)}, "time", id="361 minutes out"),
        pytest.param({"minutes": (360, 406)}, "time", id="406 minutes back"),
    ],
)
def test_the_offers_that_fit_a_long_weekend(offer: dict[str, Any], expected: str | None) -> None:
    assert reason("REK:long_weekend", **offer) == expected


@pytest.mark.parametrize(
    ("depart", "back", "offer", "expected"),
    [
        pytest.param("05", "11", {}, "dates", id="7 days"),
        pytest.param("04", "11", {}, None, id="8 days"),
        pytest.param("05", "14", {}, None, id="10 days"),
        pytest.param("04", "14", {}, "dates", id="11 days"),
        pytest.param("03", "11", {}, "dates", id="leaves the evening before the break"),
        pytest.param("06", "14", {"back_times": ("15:09", "23:59", 0)}, None, id="lands on the last day at 23:59"),
        pytest.param("06", "15", {"back_times": ("15:15", "00:05", 1)}, "dates", id="lands at 00:05 the day after"),
        pytest.param("06", "14", {"back_times": ("23:30", "06:10", 1)}, None, id="takes off the day before it lands"),
        pytest.param("04", "11", {"out_times": ("04:59", "13:00", 0)}, "dates", id="leaves on the first day at 04:59"),
        pytest.param("04", "11", {"out_times": ("05:00", "13:01", 0)}, None, id="leaves on the first day at 05:00"),
        pytest.param("05", "12", {"out_times": ("00:05", "08:06", 0)}, None, id="leaves on the second day at 00:05"),
        pytest.param("04", "11", {"minutes": (600, 645)}, None, id="600 minutes out, 645 back"),
        pytest.param("04", "11", {"minutes": (601, 645)}, "time", id="601 minutes out"),
        pytest.param("04", "11", {"minutes": (600, 646)}, "time", id="646 minutes back"),
    ],
)
def test_the_offers_that_fit_8_days_of_spring_break(
    depart: str, back: str, offer: dict[str, Any], expected: str | None
) -> None:
    dates = {"depart": f"2027-03-{depart}", "back": f"2027-03-{back}"}
    assert reason("LIM:break_8@spring-2027", dest="LIM", **dates, **offer) == expected


@pytest.mark.parametrize(
    ("back", "offer", "expected"),
    [
        pytest.param("14", {"minutes": (2400, 2600)}, None, id="no travel time is too long"),
        pytest.param("13", {}, "dates", id="10 days"),
        pytest.param("14", {"back_times": ("11:05", "10:50", 0)}, None, id="lands before it takes off, by the clock"),
        pytest.param("14", {"back_times": ("00:05", "23:35", -1)}, None, id="takes off on March 15, lands on March 14"),
        pytest.param("15", {"back_times": ("00:35", "00:05", 0)}, "dates", id="lands on March 15"),
    ],
)
def test_the_offers_across_the_date_line_that_fit_11_days_of_spring_break(
    back: str, offer: dict[str, Any], expected: str | None
) -> None:
    dates = {"depart": "2027-03-04", "back": f"2027-03-{back}"}
    assert reason("TYO:break_11@spring-2027", dest="HND", **dates, **offer) == expected


@pytest.mark.parametrize(
    ("offer", "expected"),
    [
        ({"home": "DCA", "depart": "2027-04-09", "minutes": (361, 406)}, "airport"),
        ({"dest": "AEY", "out_times": ("00:05", "09:50", 0)}, "airport"),
        ({"home": "DCA", "minutes": (361, 375)}, "airport"),
        ({"depart": "2027-04-09", "minutes": (361, 406)}, "dates"),
        ({"out_times": ("00:05", "09:50", 0), "minutes": (361, 375)}, "dates"),
        ({"back_times": ("23:55", "05:10", 1), "minutes": (345, 406)}, "dates"),
    ],
)
def test_the_first_reason_counts_airport_before_dates_before_time(offer: dict[str, Any], expected: str) -> None:
    assert reason("REK:long_weekend", **offer) == expected


@pytest.mark.parametrize(
    ("hour", "take_off", "expected"),
    [(0, "00:00", None), (17, "16:59", "dates"), (17, "17:00", None), (23, "22:59", "dates"), (23, "23:00", None)],
)
def test_the_first_hour_of_a_class_day_is_a_setting(hour: int, take_off: str, expected: str | None) -> None:
    ctx = context({"trips": {"first_day_from_hour": hour}})
    times = (take_off, "08:55", 1)
    assert reason("REK:long_weekend", ctx, out_times=times) == expected
    first_day = {"depart": "2027-03-04", "back": "2027-03-11"}
    assert reason("LIM:break_8@spring-2027", ctx, dest="LIM", out_times=times, **first_day) == expected


def test_a_break_trip_keeps_clear_of_a_blackout_inside_the_break() -> None:
    ctx = context({"calendar": {"blackouts": [closed("2027-06-01", "2027-06-01")]}})

    def trip(depart: str, back: str) -> str | None:
        return reason("LIM:break_8@postgrad-2027", ctx, depart=f"2027-{depart}", back=f"2027-{back}", dest="LIM")

    assert [trip("05-24", "05-31"), trip("06-02", "06-09")] == [None, None]
    assert [trip("05-25", "06-01"), trip("05-28", "06-04"), trip("06-01", "06-08")] == ["dates"] * 3


def test_an_offer_no_longer_fits_when_its_days_are_too_near_or_too_far() -> None:
    assert reason("REK:long_weekend", context(today="2027-04-07")) is None
    assert reason("REK:long_weekend", context(today="2027-04-08")) == "dates"  # the lead time is one day
    assert reason("REK:long_weekend", replace(CTX, horizon_days=124)) is None  # until 2027-04-11
    assert reason("REK:long_weekend", replace(CTX, horizon_days=123)) == "dates"


def reference_misfit(slot: str, offer: Offer, options: list[tuple[date, date]]) -> str | None:
    """The rules of the tests' settings for Reykjavik, written out in points of time."""
    area = {"EWR": "NY", "JFK": "NY", "PHL": "PA", "IAD": "DC", "BWI": "DC", "DCA": "DC"}
    out, back = offer.outbound, offer.inbound
    if not {out.dest, back.origin} <= {"KEF", "RKV"} or area.get(out.origin, "?") != area.get(back.dest):
        return "airport"
    leaves, lands = datetime.fromisoformat(out.departs), datetime.fromisoformat(back.arrives)
    if (leaves.date(), lands.date()) not in options:
        return "dates"
    if (slot == WEEKEND or leaves.date() == D("2027-03-04")) and leaves.time() < time(5, 0):
        return "dates"
    if slot == WEEKEND and datetime.fromisoformat(back.departs).date() != lands.date():
        return "dates"
    limits = {WEEKEND: (360, 405), SPRING_8: (600, 645), SPRING_11: (9999, 9999)}[slot]
    return "time" if out.minutes > limits[0] or back.minutes > limits[1] else None


def test_misfit_agrees_with_a_second_reading_of_the_rules_for_random_offers() -> None:
    ctx = context({"search": {"horizon_days": 50}}, today="2027-03-01")
    rng = random.Random(2027)
    homes = ("EWR", "JFK", "PHL", "IAD", "BWI", "DCA", "HPN")
    seen: Counter[tuple[str, str | None]] = Counter()
    fitting = {WEEKEND: ("2027-04-08", "2027-04-11"), SPRING_8: ("2027-03-04", "2027-03-12")}
    for slot, (depart, back) in {**fitting, SPRING_11: ("2027-03-04", "2027-03-14")}.items():
        trip = make_trip(f"REK:{slot}", ctx=ctx)
        options = reference_options(trip.slot, ctx)
        for _ in range(1500):
            changes: dict[str, Any] = {
                "origin": rng.choice(homes),
                "home": rng.choice(homes),
                "dest": rng.choice(("KEF", "RKV", "AEY")),
                "leave_from": rng.choice(("KEF", "RKV", "AEY")),
                "depart": str(D(depart) + timedelta(days=rng.randrange(-1, 2))),
                "back": str(D(back) + timedelta(days=rng.randrange(-1, 2))),
                "out_times": (rng.choice(("00:05", "04:59", "05:00", "23:59")), "12:00", 1),
                "back_times": rng.choice((("00:05", "23:35", -1), ("11:05", "10:50", 0), ("23:55", "02:10", 1))),
                "minutes": (rng.choice((360, 361, 600, 601)), rng.choice((405, 406, 645, 646))),
            }
            picked = {key: changes[key] for key in rng.sample(sorted(changes), rng.randrange(4))}
            offer = make_offer(**{"depart": depart, "back": back, "leave_from": "KEF", **picked})
            expected = reference_misfit(slot, offer, options)
            assert misfit(trip, offer, ctx) == expected, (slot, picked)
            seen[slot, expected] += 1
    assert len(seen) == 11 and min(seen.values()) > 50, seen  # every reason for every slot; break_11 has no limit


# ---- eligibility ---------------------------------------------------------------------------------


def test_min_travel_minutes_rounds_half_up() -> None:
    assert min_travel_minutes(0) == 24  # the fixed 0.4 hours
    assert min_travel_minutes(900) == 84  # one hour at 900 km/h and the fixed 0.4 hours
    assert min_travel_minutes(5032.5) == 360  # 359.5
    assert min_travel_minutes(5047.5) == 361  # 360.5; round() would give 360


def test_the_city_facts_of_reykjavik_lima_and_tokyo() -> None:
    facts = [city_facts(CATALOG.city(code), CATALOG.origins, CTX.rules) for code in ("REK", "LIM", "TYO")]
    assert [f.distance_km for f in facts] == pytest.approx([4198.579, 5659.563, 10847.589], abs=0.001)
    assert [f.min_travel_minutes for f in facts] == [304, 401, 747]
    assert [f.eligible for f in facts] == [TRIP_TYPES, ("break_8", "break_11"), ("break_11",)]


def test_the_distance_is_measured_from_the_nearest_origin() -> None:
    jfk, rek = CATALOG.origin("JFK"), CATALOG.city("REK")
    assert nearest_origin_km(jfk.lat, jfk.lon, CATALOG.origins) == 0.0
    each = [nearest_origin_km(rek.lat, rek.lon, [origin]) for origin in CATALOG.origins]
    assert nearest_origin_km(rek.lat, rek.lon, CATALOG.origins) == min(each) < max(each)


def test_eligibility_at_the_limits() -> None:
    rules = TripRules()
    assert eligible_trip_types(5032.5, rules) == TRIP_TYPES  # 360 minutes
    assert eligible_trip_types(5047.5, rules) == ("break_8", "break_11")  # 361
    assert eligible_trip_types(8632.5, rules) == ("break_8", "break_11")  # 600
    assert eligible_trip_types(8647.5, rules) == ("break_11",)  # 601
    assert eligible_trip_types(20000, rules) == ("break_11",)  # no limit
    off = replace(rules, long_weekend=LongWeekendRule(enabled=False), break_11=BreakRule(False, 11, 21, None))
    assert eligible_trip_types(0, off) == ("break_8",)
    assert eligible_trip_types(20000, off) == ()


def test_exactly_15_55_and_119_cities_are_eligible() -> None:
    facts = {city.code: city_facts(city, CATALOG.origins, CTX.rules) for city in CATALOG.cities()}
    eligible = {t: {code for code, f in facts.items() if t in f.eligible} for t in TRIP_TYPES}
    assert [len(eligible[t]) for t in TRIP_TYPES] == [15, 55, 119]
    assert eligible["long_weekend"] == LONG_WEEKEND_CITIES
    assert eligible["long_weekend"] < eligible["break_8"] < eligible["break_11"] == set(facts)
    # The cities nearest to the limits of 360 and 600 minutes, on each side.
    minutes = sorted((f.min_travel_minutes, code) for code, f in facts.items())
    assert minutes[14:16] == [(314, "UIO"), (393, "SID")]
    assert minutes[54:56] == [(589, "MVD"), (611, "LCA")]


# ---- the trip universe and the coverage order ----------------------------------------------------


def test_the_trip_universe_on_the_reference_date() -> None:
    universe = trip_universe(CATALOG, CTX)
    assert len(universe) == len({t.key for t in universe}) == 363
    assert [Counter(t.slot.id for t in universe)[name] for name in SLOT_IDS] == [15, 55, 119, 55, 119]
    # Catalog order: nation, city, slot.
    assert universe == sorted(universe, key=lambda t: (t.nation_index, t.city_rank, t.slot.order))
    assert [CATALOG.nations[t.nation_index].iso2 for t in universe] == [t.iso2 for t in universe]
    assert [t.key for t in universe[:4]] == [f"BUE:{name}" for name in SLOT_IDS[1:]]
    assert {t.city for t in universe if t.self_transfer} == SELF_TRANSFER_CITIES
    after_spring_break = trip_universe(CATALOG, context(today="2027-03-15"))
    assert Counter(t.slot.id for t in after_spring_break) == {WEEKEND: 15, SUMMER_8: 55, SUMMER_11: 119}


def test_a_trip_carries_the_facts_of_its_city_and_the_rules_of_its_trip_type() -> None:
    trips = {t.key: t for t in trip_universe(CATALOG, CTX)}
    rek, lim = trips["REK:long_weekend"], trips["LIM:break_8@postgrad-2027"]
    assert (rek.city, rek.iso2, rek.slot, rek.trip_type) == ("REK", "IS", SLOTS[WEEKEND], "long_weekend")
    assert (rek.airports, rek.tz, rek.home_zones) == (("KEF", "RKV"), "Atlantic/Reykjavik", ("America/New_York",))
    assert (rek.nation_index, rek.city_rank, rek.coverage_key) == (34, 0, (0, 0, 34))
    assert (rek.distance_km, rek.min_travel_minutes) == (pytest.approx(4198.579, abs=0.001), 304)
    assert (rek.max_travel_minutes, rek.return_max_travel_minutes, rek.self_transfer) == (360, 405, False)
    assert (lim.max_travel_minutes, lim.return_max_travel_minutes, lim.tz) == (600, 645, "America/Lima")
    fun = trips["FUN:break_11@postgrad-2027"]
    assert (fun.max_travel_minutes, fun.return_max_travel_minutes, fun.self_transfer) == (None, None, True)


def test_the_home_zones_are_the_zones_of_the_home_airports_each_once() -> None:
    doc = small_catalog_doc()
    doc["origins"][2]["tz"] = "America/Chicago"
    zones = {t.home_zones for t in trip_universe(catalog_from_dict(doc), CTX)}
    assert zones == {("America/New_York", "America/Chicago")}


def test_the_trips_follow_the_trip_rules() -> None:
    rules = {"return_slack_minutes": 0, "long_weekend": {"max_travel_minutes": 304}}
    trips = {t.key: t for t in trip_universe(CATALOG, context({"trips": rules}))}
    # The fastest conceivable flight takes 304 minutes to Reykjavik, 309 to Paramaribo and 314 to Quito.
    assert {t.city for t in trips.values() if t.trip_type == "long_weekend"} == LONG_WEEKEND_CITIES - {"PBM", "UIO"}
    lim = trips["LIM:break_8@spring-2027"]
    assert (lim.max_travel_minutes, lim.return_max_travel_minutes) == (600, 600)
    universe = trip_universe(CATALOG, context({"trips": {"long_weekend": {"enabled": False}}}))
    assert len(universe) == 348 and {t.slot.order for t in universe if t.slot.id == SPRING_8} == {0}


def test_the_coverage_order_on_the_reference_date() -> None:
    universe = trip_universe(CATALOG, CTX)
    assert len({t.coverage_key for t in universe}) == len(universe)  # unique, so the order is total
    order = [t.key for t in sorted(universe, key=lambda t: t.coverage_key)]
    # First all long weekends from Quito to Reykjavik, then spring break, 8 days, from Buenos Aires on.
    assert order[:3] == ["UIO:long_weekend", "PBM:long_weekend", "BZE:long_weekend"]
    assert {key.split(":")[0] for key in order[:15]} == LONG_WEEKEND_CITIES
    assert order[14:16] == ["REK:long_weekend", "BUE:break_8@spring-2027"]


def test_with_a_second_city_every_trip_of_pe2_comes_after_every_trip_of_a_primary_city() -> None:
    universe = trip_universe(small_catalog(second_city=True), CTX)
    ordered = sorted(universe, key=lambda t: t.coverage_key)
    assert [t.city_rank for t in ordered] == [0] * 17 + [1] * 4
    assert [t.key for t in ordered[17:]] == [f"PE2:{name}" for name in SLOT_IDS[1:]]
    # In catalog order Peru's second city follows Lima.
    assert [t.city for t in universe[:9]] == ["LIM"] * 4 + ["PE2"] * 4 + ["FUN"]


# ---- the query of a trip ---------------------------------------------------------------------------


def closed(first: str, last: str, name: str = "closed") -> dict[str, str]:
    return {"id": name, "name": name, "first_day": first, "last_day": last}


def queries(overrides: dict[str, Any] | None = None, doc: dict[str, Any] | None = None) -> dict[str, str]:
    """Trip key -> query, for every trip of the small catalog (or of `doc`) on the reference date."""
    catalog = small_catalog() if doc is None else catalog_from_dict(doc)
    return {t.key: t.query for t in trip_universe(catalog, context(overrides))}


def changed(now: dict[str, str]) -> set[str]:
    """The trips whose query is another one than with the settings of the tests."""
    return {key for key, query in now.items() if query != QUERIES[key]}


QUERIES = queries()
SPRING_DAYS = closed("2027-03-04", "2027-03-14", "spring-2027")
SUMMER_DAYS = closed("2027-05-17", "2027-07-16", "postgrad-2027")
BLACKOUTS = [
    closed("2026-12-11", "2026-12-17", "fall-finals-2026"),
    closed("2027-05-01", "2027-05-07", "spring-finals-2027"),
    closed("2027-05-13", "2027-05-16", "commencement-2027"),
]


def with_blackout(first: str, last: str) -> dict[str, Any]:
    return {"calendar": {"blackouts": [*BLACKOUTS, closed(first, last)]}}


def test_a_query_is_12_hexadecimal_digits_and_belongs_to_one_trip() -> None:
    found = [t.query for t in trip_universe(CATALOG, CTX)]
    assert all(re.fullmatch("[0-9a-f]{12}", query) for query in found)
    assert len(set(found)) == 363


@pytest.mark.parametrize(
    ("overrides", "slots"),
    [
        ({"home_areas": [["EWR", "JFK", "PHL"], ["IAD", "BWI", "DCA"]]}, SLOT_IDS),
        ({"search": {"horizon_days": 364}}, SLOT_IDS),
        ({"search": {"min_lead_days": 2}}, SLOT_IDS),
        ({"trips": {"first_day_from_hour": 6}}, SLOT_IDS),
        ({"trips": {"long_weekend": {"depart_weekday": "FRI"}}}, (WEEKEND,)),
        ({"trips": {"long_weekend": {"nights": 4}}}, (WEEKEND,)),
        # The flight home of a long weekend may still take 405 minutes, the flight out 15 more than now.
        ({"trips": {"return_slack_minutes": 30, "long_weekend": {"max_travel_minutes": 375}}}, (WEEKEND, *BREAK_8)),
        ({"trips": {"break_8": {"max_travel_minutes": 601}}}, BREAK_8),
        ({"trips": {"break_11": {"max_travel_minutes": 3000}}}, (SPRING_11, SUMMER_11)),
        ({"trips": {"return_slack_minutes": 46}}, (WEEKEND, *BREAK_8)),  # break_11 has no limit
        ({"trips": {"break_8": {"days_min": 9}}}, BREAK_8),
        ({"trips": {"break_8": {"days_max": 9}}}, BREAK_8),
        ({"trips": {"break_11": {"days_max": 20}}}, (SPRING_11, SUMMER_11)),
        ({"calendar": {"breaks": [{**SPRING_DAYS, "first_day": "2027-03-03"}, SUMMER_DAYS]}}, (SPRING_8, SPRING_11)),
        ({"calendar": {"breaks": [SPRING_DAYS, {**SUMMER_DAYS, "last_day": "2027-07-15"}]}}, (SUMMER_8, SUMMER_11)),
        ({"calendar": {"blackouts": BLACKOUTS[1:]}}, (WEEKEND,)),
        (with_blackout("2027-04-10", "2027-04-10"), (WEEKEND,)),
        (with_blackout("2027-03-01", "2027-03-03"), (WEEKEND,)),  # ends the day before spring break
        (with_blackout("2027-03-01", "2027-03-04"), (WEEKEND, SPRING_8)),  # and leaves no 11 days of it
        (with_blackout("2027-03-14", "2027-03-20"), (WEEKEND, SPRING_8)),
        (with_blackout("2027-03-15", "2027-03-20"), (WEEKEND,)),  # starts the day after spring break
        (with_blackout("2027-06-01", "2027-06-02"), (WEEKEND, SUMMER_8, SUMMER_11)),
    ],
    ids=lambda value: json.dumps(value)[:90] if isinstance(value, dict) else "",
)
def test_a_rule_changes_the_query_of_exactly_the_trips_it_concerns(
    overrides: dict[str, Any], slots: tuple[str, ...]
) -> None:
    now = queries(overrides)
    assert {key.partition(":")[2] for key in now} >= {*slots, WEEKEND, SPRING_8, SUMMER_8, SUMMER_11}
    assert changed(now) == {key for key in now if key.partition(":")[2] in slots}


BUDGET = dict(
    enabled=False, base_url="http://127.0.0.1:8080", user_agent="x", timeout_seconds=5, min_gap_seconds=9,
    max_requests_per_run=10, time_budget_seconds=60, max_error_streak=1, recheck_deals=0,
)  # fmt: skip


@pytest.mark.parametrize(
    "overrides",
    [
        {"calendar": {"name": "Another name", "note": None}},
        {"calendar": {"breaks": [{**SUMMER_DAYS, "name": "Summer"}, {**SPRING_DAYS, "name": "March"}]}},
        {"calendar": {"blackouts": [{**b, "id": f"x-{n}", "name": "x"} for n, b in enumerate(reversed(BLACKOUTS))]}},
        {"calendar": {"breaks": [SPRING_DAYS, SUMMER_DAYS, closed("2027-08-01", "2027-08-05", "short")]}},
        {"home_areas": [["DCA", "IAD", "BWI"], ["JFK", "EWR"], ["PHL"]]},
        {"kiwi": BUDGET},
        {"state": {"fare_ttl_hours": 24}, "history": {"min_baseline_days": 9, "window_days": 90}},
        {"scoring": {"clamp_pct": 30}, "alerts": {"min_drop_pct": 35}, "schedule": {"cadence_hours": 12}},
        {"search": {"market": "gb"}, "telemetry": {"max_runs": 10}, "dashboard": {"url": "https://example.org/"}},
    ],
    ids=lambda value: json.dumps(value)[:90],
)
def test_names_order_and_the_search_budget_do_not_change_a_query(overrides: dict[str, Any]) -> None:
    assert queries(overrides) == QUERIES


def test_the_id_of_a_break_does_not_change_a_query() -> None:
    renamed = queries({"calendar": {"breaks": [{**SPRING_DAYS, "id": "march"}, SUMMER_DAYS]}})
    assert renamed["LIM:break_8@march"] == QUERIES["LIM:break_8@spring-2027"]


def test_the_query_follows_the_airports_but_not_their_order() -> None:
    doc = small_catalog_doc()
    iceland = doc["nations"][2]["cities"][0]
    doc["origins"].reverse()
    iceland["airports"].reverse()
    assert queries(doc=doc) == QUERIES
    iceland["airports"] = ["KEF"]
    assert changed(queries(doc=doc)) == {f"REK:{name}" for name in SLOT_IDS}
    doc["origins"].pop()
    assert changed(queries(doc=doc)) == set(QUERIES)


def test_a_self_transfer_changes_the_queries_of_its_city_only() -> None:
    def cities(allowed: list[str]) -> set[str]:
        return {key.partition(":")[0] for key in changed(queries({"kiwi": {"self_transfer": allowed}}))}

    assert cities(["FUN"]) == set()  # the other cities of the tests' settings are not in the small catalog
    assert cities(["FUN", "LIM"]) == {"LIM"}
    assert cities([]) == {"FUN"}


def test_a_query_is_the_same_on_every_day_and_in_every_process() -> None:
    settings = make_settings()
    for day in days_between(TODAY, D("2027-07-10")):
        universe = trip_universe(small_catalog(), make_ctx(day, settings))
        assert universe and all(t.query == QUERIES[t.key] for t in universe), day
    code = "import json, tests.conftest, tests.test_trips as t; print(json.dumps(t.QUERIES))"  # conftest: the settings
    env = {**os.environ, "PYTHONHASHSEED": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    out = subprocess.run([sys.executable, "-c", code], env=env, cwd=ROOT, capture_output=True, check=True)
    assert json.loads(out.stdout) == QUERIES


# ---- the small catalog and make_trip -------------------------------------------------------------


def test_the_small_catalog_copies_five_nations_and_the_origins_of_the_real_catalog() -> None:
    real = json.loads(TARGETS_PATH.read_text(encoding="utf-8"))
    doc = small_catalog_doc()
    assert doc["origins"] == real["origins"]
    assert doc["nations"] == [n for n in real["nations"] if n["iso2"] in {"PE", "TV", "IS", "MC", "JP"}]


def test_the_small_catalog_has_a_city_for_every_role() -> None:
    catalog = small_catalog()
    eligible = {c.code: city_facts(c, catalog.origins, CTX.rules).eligible for c in catalog.cities()}
    breaks, long_break = ("break_8", "break_11"), ("break_11",)
    assert eligible == {"LIM": breaks, "FUN": long_break, "REK": TRIP_TYPES, "NCE": breaks, "TYO": long_break}
    assert (catalog.city("NCE").is_gateway, catalog.city("NCE").located_in_iso2) == (True, "FR")
    lima, second = small_catalog(second_city=True).nation("PE").cities
    assert (second.code, second.airports, second.lat, second.lon) == ("PE2", ("PE2",), lima.lat, lima.lon)


def test_make_trip_takes_the_trip_from_the_trip_universe() -> None:
    assert make_trip("REK:long_weekend") in trip_universe(small_catalog(), CTX)
    assert make_trip("JIB:break_11@postgrad-2027", catalog=CATALOG).airports == ("JIB",)
    with pytest.raises(KeyError, match="TYO:long_weekend"):
        make_trip("TYO:long_weekend")  # Tokyo is eligible for break_11 only
    with pytest.raises(KeyError, match="REK:break_11@spring-2027"):
        make_trip("REK:break_11@spring-2027", ctx=context(today="2027-03-04"))  # the slot has no option left


# ---- labels --------------------------------------------------------------------------------------


def test_the_labels_name_the_break_and_the_shortest_trip() -> None:
    assert [slot_label(s, CTX) for s in all_slots(CTX)] == [
        "Long weekend",
        "Spring break, 8+ days",
        "Spring break, 11+ days",
        "After graduation, 8+ days",
        "After graduation, 11+ days",
    ]
    assert [trip_type_label(t, CTX.rules) for t in TRIP_TYPES] == ["Long weekend", "Break, 8+ days", "Break, 11+ days"]


@pytest.mark.parametrize(
    ("days_min", "days_max", "text"),
    [(8, 9, "8+ days"), (9, 10, "9+ days"), (8, 8, "8 days"), (2, 2, "2 days"), (1, 1, "1 day"), (1, 2, "1+ days")],
)
def test_a_label_has_a_plus_only_when_trips_can_be_longer(days_min: int, days_max: int, text: str) -> None:
    ctx = context({"trips": {"break_8": {"days_min": days_min, "days_max": days_max}}})
    assert slot_label(SLOTS[SPRING_8], ctx) == f"Spring break, {text}"
    assert trip_type_label("break_8", ctx.rules) == f"Break, {text}"
    assert trip_type_label("break_11", ctx.rules) == "Break, 11+ days"


def test_an_unknown_trip_type_or_break_raises() -> None:
    weekend: Any = "weekend"
    with pytest.raises(ValueError, match="unknown trip type 'weekend'"):
        TripRules().limit_out(weekend)
    with pytest.raises(ValueError, match="unknown trip type 'weekend'"):
        trip_type_label(weekend, TripRules())
    with pytest.raises(KeyError):
        slot_label(Slot("break_8@winter-2026", "break_8", "winter-2026", 5), CTX)
    with pytest.raises(ValueError, match="has no break"):
        is_option(Slot("break_8", "break_8", None, 1), D("2027-03-04"), D("2027-03-11"), CTX)
