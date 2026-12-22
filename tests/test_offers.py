"""The stored offers (ARCHITECTURE.md §5.5, §6.2): what an answer and a failed attempt leave behind, which offers
count today, the freshness counters (§9.3), and the file with everything it refuses."""

from __future__ import annotations

import json
import random
from collections.abc import Iterator, Sequence
from copy import deepcopy
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from skywatch.history.offers import (
    OfferStore,
    TripRecord,
    current_offers,
    freshness,
    is_usable,
    load_offers,
    save_offers,
)
from skywatch.history.statefile import StateFileError, StateModeError
from skywatch.models import Bags, Flight, Offer
from skywatch.timeutil import iso_utc, parse_iso
from skywatch.trips import Trip, trip_universe
from tests.fixtures.core import NOW, make_ctx, make_offer, make_settings, make_store, small_catalog

CTX = make_ctx(NOW.date())  # 2027-01-20, so the first possible departure is 2027-01-21
TRIPS = {trip.key: trip for trip in trip_universe(small_catalog(), CTX)}
REK, LIM, NCE = (TRIPS[key] for key in ("REK:long_weekend", "LIM:break_8@spring-2027", "NCE:break_8@spring-2027"))
REK_CHANGED = replace(REK, query="0123456789ab")  # the same trip after a change of its rules

MON, TUE, WED = "2027-01-18T07:17:05Z", "2027-01-19T08:17:31Z", "2027-01-20T16:17:12Z"
APRIL, JUNE = make_offer(461), make_offer(489, "2027-06-03", "2027-06-06")


def _known(store: OfferStore, trip: Trip) -> tuple[str, str | None, tuple[Offer, ...], bool] | None:
    record = store.record(trip)
    return None if record is None else (record.tried_at, record.checked_at, record.offers, record.failed)


# ---- an answer and a failed attempt ---------------------------------------------------------------


def test_an_answer_replaces_everything_known_about_the_trip() -> None:
    store = make_store((REK, MON, [APRIL, JUNE]))
    assert store.record(REK) == TripRecord(query=REK.query, tried_at=MON, checked_at=MON, offers=(APRIL, JUNE))
    store.put_answer(REK, [JUNE], TUE)
    assert _known(store, REK) == (TUE, TUE, (JUNE,), False)
    store.put_answer(REK, [], WED)  # nothing that fits is an answer too
    assert _known(store, REK) == (WED, WED, (), False)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param([], (WED, None, ()), id="never asked"),
        pytest.param([(REK, MON, None)], (WED, None, ()), id="failed before"),
        pytest.param([(REK, MON, [APRIL, JUNE])], (WED, MON, (APRIL, JUNE)), id="answered before"),
        pytest.param([(REK, MON, [])], (WED, MON, ()), id="nothing fitted before"),
        pytest.param([(REK, MON, [APRIL]), (REK, TUE, None)], (WED, MON, (APRIL,)), id="answered, then failed"),
        pytest.param([(REK_CHANGED, MON, [APRIL])], (WED, None, ()), id="answered under another query"),
    ],
)
def test_a_failed_attempt_moves_the_last_try_and_keeps_the_rest(before: list[Any], after: tuple[Any, ...]) -> None:
    store = make_store(*before, (REK, WED, None))
    assert _known(store, REK) == (*after, True)


def test_an_answer_ends_a_series_of_failures() -> None:
    store = make_store((REK, MON, None), (REK, TUE, None), (REK, WED, [APRIL]))
    assert _known(store, REK) == (WED, WED, (APRIL,), False)


def test_a_failure_with_an_earlier_clock_leaves_a_file_that_loads(tmp_path: Path) -> None:
    store = make_store((REK, TUE, [APRIL]), (REK, MON, None))
    save_offers(tmp_path / "offers.json", store, mode="live", now=NOW)
    record = load_offers(tmp_path / "offers.json", mode="live").record(REK)
    assert record is not None
    assert (record.tried_at, record.checked_at, record.offers) == (TUE, TUE, (APRIL,))


@pytest.mark.parametrize("at", ["", "2027-01-21", "2027-01-21T07:17:05", "2027-01-21T07:17Z", "2027-02-30T07:17:05Z"])
def test_a_time_that_the_file_refuses_is_refused_at_once(at: str) -> None:
    store = make_store((REK, MON, [APRIL]))
    with pytest.raises(ValueError):
        store.put_answer(REK, [], at)
    with pytest.raises(ValueError):
        store.put_failure(REK, at)
    assert _known(store, REK) == (MON, MON, (APRIL,), False)


def test_a_record_belongs_to_one_query() -> None:
    store = make_store((REK, MON, [APRIL]))
    assert store.record(REK_CHANGED) is None and store.record(LIM) is None
    assert _known(store, REK) == (MON, MON, (APRIL,), False)
    store.put_answer(REK_CHANGED, [JUNE], TUE)
    assert store.record(REK) is None
    assert _known(store, REK_CHANGED) == (TUE, TUE, (JUNE,), False)


def test_prune_drops_gone_trips_and_names_those_with_another_query() -> None:
    gone = TRIPS["TYO:break_11@spring-2027"]
    store = make_store((REK, MON, [APRIL]), (gone, MON, [APRIL]), (NCE, TUE, [JUNE]), (LIM, MON, None))
    universe = [REK_CHANGED, NCE, LIM, TRIPS["FUN:break_11@spring-2027"]]
    assert store.prune(universe) == {"REK:long_weekend"}
    assert store.trip_keys() == ["LIM:break_8@spring-2027", "NCE:break_8@spring-2027"]
    assert (_known(store, LIM), _known(store, NCE)) == ((MON, None, (), True), (TUE, TUE, (JUNE,), False))
    assert store.prune(universe) == set()


# ---- the offers of an answer ----------------------------------------------------------------------


def _weekend(price: int, day: int, minutes=(345, 375), *, off="23:10", home="22:05", nights=3) -> Offer:
    """A trip from June `day` that takes off at `off` and lands at home at `home`, `nights` days later."""
    days = f"2027-06-{day:02}", f"2027-06-{day + nights:02}"
    return make_offer(price, *days, minutes=minutes, out_times=(off, "08:55", 1), back_times=("10:00", home, 0))


@pytest.mark.parametrize(
    ("answer", "kept"),
    [
        pytest.param([_weekend(500, 3), _weekend(480, 10), _weekend(461, 3)], [2, 1], id="one per departure day"),
        pytest.param(
            [_weekend(price, day) for price, day in ((455, 1), (410, 2), (450, 3), (420, 4), (440, 5), (430, 6))],
            [1, 3, 5, 4, 2],
            id="five of six days",
        ),
        pytest.param(
            [*(_weekend(300 + n, 3) for n in range(6)), *(_weekend(400 + day, day) for day in (4, 5, 6, 7))],
            [0, 6, 7, 8, 9],
            id="six offers of one day take one place",
        ),
        pytest.param([_weekend(401, 3, nights=4), _weekend(402, 4), _weekend(403, 3)], [0, 1], id="any day of return"),
        pytest.param([_weekend(460, 3, (300, 421)), _weekend(460, 3, (345, 375))], [1], id="less travel time in all"),
        pytest.param([_weekend(460, 3), _weekend(460, 3, off="08:00")], [1], id="then the earlier take-off"),
        pytest.param([_weekend(460, 3), _weekend(460, 3, home="21:55")], [1], id="then the earlier landing"),
        pytest.param([_weekend(460, 3, (346, 375)), _weekend(460, 10), _weekend(460, 4)], [2, 1, 0], id="equal prices"),
        pytest.param([_weekend(459, 10, (900, 900)), _weekend(460, 3)], [0, 1], id="a dollar beats any travel time"),
    ],
)
def test_an_answer_keeps_the_best_offer_of_at_most_five_days(answer: list[Offer], kept: list[int]) -> None:
    for offers in (answer, answer[::-1]):
        record = make_store((REK, MON, offers)).record(REK)
        assert record is not None
        assert record.offers == tuple(answer[n] for n in kept)


# ---- what counts today ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ttl_hours", "now", "counts"),
    [
        (168, "2027-01-25T07:17:05Z", True),  # exactly seven days after the answer
        (168, "2027-01-25T07:17:06Z", False),
        (24, "2027-01-19T07:17:05Z", True),
        (24, "2027-01-19T07:17:06Z", False),
    ],
)
def test_an_answer_counts_for_exactly_the_ttl(ttl_hours: int, now: str, counts: bool) -> None:
    at = parse_iso(now)
    answered = make_store((REK, MON, [JUNE]))
    then_failed = make_store((REK, MON, [JUNE]), (REK, "2027-01-19T07:00:00Z", None))  # does not prolong it
    for record in (answered.record(REK), then_failed.record(REK)):
        offers = current_offers(record, ctx=make_ctx(at.date()), now=at, ttl_hours=ttl_hours)
        assert offers == ((JUNE,) if counts else ())
        assert is_usable(record, now=at, ttl_hours=ttl_hours) is counts


@pytest.mark.parametrize(
    ("today", "min_lead_days", "prices"),
    [
        (date(2027, 1, 20), 1, [450, 480, 510]),  # the first departure is tomorrow
        (date(2027, 1, 21), 1, [450, 510]),
        (date(2027, 1, 20), 8, [450, 510]),
        (date(2027, 1, 20), 9, [510]),
        (date(2027, 2, 4), 1, []),
    ],
)
def test_a_departure_before_the_first_possible_day_does_not_count(
    today: date, min_lead_days: int, prices: list[int]
) -> None:
    ctx = make_ctx(today, make_settings({"search": {"min_lead_days": min_lead_days}}))
    offers = [
        make_offer(450, "2027-01-28", "2027-01-31"),
        make_offer(480, "2027-01-21", "2027-01-24"),
        make_offer(510, "2027-02-04", "2027-02-07"),
    ]
    record = make_store((REK, WED, offers)).record(REK)
    assert [offer.price_usd for offer in current_offers(record, ctx=ctx, now=NOW, ttl_hours=168)] == prices


def test_only_an_answer_makes_a_trip_usable() -> None:
    store = make_store((REK, WED, None), (LIM, WED, []))
    for record, usable in ((None, False), (store.record(REK), False), (store.record(LIM), True)):
        assert is_usable(record, now=NOW, ttl_hours=168) is usable
        assert current_offers(record, ctx=CTX, now=NOW, ttl_hours=168) == ()


# ---- freshness ------------------------------------------------------------------------------------


def _counts(*values: float | None) -> dict[str, Any]:
    checked = ("checked_1d", "checked_3d", "checked_7d", "never_checked")
    names = ("trips_total", "trips_with_price", *checked, "last_try_failed", "median_age_hours")
    return dict(zip(names, values, strict=True))


def _ago(hours: int = 0, seconds: int = 0) -> str:
    return iso_utc(NOW - timedelta(hours=hours, seconds=seconds))


def test_freshness_counts_every_trip_and_every_slot() -> None:
    spring = {city: TRIPS[f"{city}:break_11@spring-2027"] for city in ("LIM", "FUN", "REK", "NCE", "TYO")}
    store = make_store(
        (REK, _ago(3), [APRIL]),
        (LIM, _ago(24), [APRIL]),
        (NCE, _ago(24, 1), []),
        (replace(TRIPS["REK:break_8@spring-2027"], query="0123456789ab"), _ago(1), [APRIL]),  # counts as never checked
        (spring["LIM"], _ago(72), [APRIL]),
        (spring["LIM"], _ago(5), None),
        (spring["FUN"], _ago(72, 1), [make_offer(300, "2027-01-20", "2027-01-30")]),  # too late to leave
        (spring["REK"], _ago(168), [APRIL]),
        (spring["NCE"], _ago(168, 1), [APRIL]),
        (spring["TYO"], _ago(2), None),
    )
    assert freshness(store, list(TRIPS.values()), ctx=CTX, now=NOW, ttl_hours=168) == {
        **_counts(17, 4, 2, 4, 6, 9, 2, 48.0),  # the prices are 3, 24, 72 and 168 hours old
        "by_slot": {
            "long_weekend": _counts(1, 1, 1, 1, 1, 0, 0, 3.0),
            "break_8@spring-2027": _counts(3, 1, 1, 2, 2, 1, 0, 24.0),
            "break_11@spring-2027": _counts(5, 2, 0, 1, 3, 0, 2, 120.0),
            "break_8@postgrad-2027": _counts(3, 0, 0, 0, 0, 3, 0, None),
            "break_11@postgrad-2027": _counts(5, 0, 0, 0, 0, 5, 0, None),
        },
    }
    with_a_short_ttl = freshness(store, list(TRIPS.values()), ctx=CTX, now=NOW, ttl_hours=71)
    assert {**with_a_short_ttl, "by_slot": None} == {**_counts(17, 2, 2, 4, 6, 9, 2, 13.5), "by_slot": None}


@pytest.mark.parametrize(("minutes", "hours"), [((9,), 0.2), ((15,), 0.3), ((60, 90, 600), 1.5), ((0,), 0.0)])
def test_the_median_age_is_rounded_half_up_to_one_decimal(minutes: tuple[int, ...], hours: float) -> None:
    store = make_store(*((trip, _ago(0, 60 * age), [JUNE]) for trip, age in zip((REK, LIM, NCE), minutes)))
    assert freshness(store, [REK, LIM, NCE], ctx=CTX, now=NOW, ttl_hours=168)["median_age_hours"] == hours


@pytest.mark.parametrize(
    ("today", "weekend_minutes", "slots"),
    [
        # every city is too far for a weekend with this limit
        (NOW.date(), 100, {"long_weekend": 0, "break_8@spring-2027": 3, "break_11@spring-2027": 5}),
        (date(2027, 3, 20), 360, {"long_weekend": 1}),  # spring break is over
    ],
)
def test_freshness_lists_exactly_the_active_slots(today: date, weekend_minutes: int, slots: dict[str, int]) -> None:
    ctx = make_ctx(today, make_settings({"trips": {"long_weekend": {"max_travel_minutes": weekend_minutes}}}))
    block = freshness(OfferStore(), trip_universe(small_catalog(), ctx), ctx=ctx, now=NOW, ttl_hours=168)
    slots = {**slots, "break_8@postgrad-2027": 3, "break_11@postgrad-2027": 5}
    assert block["by_slot"] == {slot: _counts(trips, 0, 0, 0, 0, trips, 0, None) for slot, trips in slots.items()}


# ---- the file -------------------------------------------------------------------------------------

_LINE = (
    '"REK:long_weekend":{"checked":"2026-12-22T02:17:05Z","offers":[{"back":{"arr":"2027-04-11T22:05",'
    '"by":["Icelandair"],"dep":"2027-04-11T19:50","from":"KEF","min":375,"stops":[],"to":"JFK"},"bags":[1,0,0],'
    '"link":"https://kiwi.com/u/9jyp445c7d","out":{"arr":"2027-04-09T08:55","by":["Icelandair"],'
    '"dep":"2027-04-08T23:10","from":"JFK","min":345,"stops":[],"to":"KEF"},"usd":460}],"query":"3f2a9c01b7de",'
    '"tried":"2026-12-22T02:17:05Z"}'
)
_FILE = f'{{\n"mode":"live",\n"schema_version":2,\n"trips":{{\n{_LINE}\n}},\n"updated_at":"2026-12-22T02:17:05Z"\n}}\n'


def test_the_file_of_one_answer(tmp_path: Path) -> None:
    path, at = tmp_path / "state" / "offers.json", "2026-12-22T02:17:05Z"
    trip = replace(REK, query="3f2a9c01b7de")
    store = make_store((trip, at, [make_offer(460, bags=Bags(1, 0, 0), link="https://kiwi.com/u/9jyp445c7d")]))
    assert save_offers(path, store, mode="live", now=parse_iso(at)) is True
    assert path.read_text(encoding="utf-8") == _FILE
    loaded = load_offers(path, mode="live")
    assert loaded.record(trip) == store.record(trip)
    assert save_offers(path, loaded, mode="live", now=NOW) is False
    assert path.read_text(encoding="utf-8") == _FILE


def test_the_order_of_insertion_does_not_show_in_the_file(tmp_path: Path) -> None:
    attempts: list[Any] = [(trip, MON, None if n % 3 else [JUNE, APRIL]) for n, trip in enumerate(TRIPS.values())]
    texts = set()
    for n, order in enumerate((attempts, attempts[::-1], random.Random(1).sample(attempts, len(attempts)))):
        save_offers(tmp_path / f"{n}.json", make_store(*order), mode="live", now=NOW)
        texts.add((tmp_path / f"{n}.json").read_text(encoding="utf-8"))
    assert len(texts) == 1
    lines = texts.pop().split("\n")
    assert [line.split('":', 1)[0][1:] for line in lines[4:-4]] == sorted(TRIPS)  # one trip per line


def test_everything_a_record_may_hold_survives_the_file(tmp_path: Path) -> None:
    names = ([], ["Aerolíneas", '"À la\n carte"', "全日空"])
    offers = (
        make_offer(1, "2027-06-03", "2027-06-03", minutes=(1, 1), out_times=("00:00", "00:01", 0), bags=Bags(0, 0, 0)),
        make_offer(460, stops=(["DUB", "LGW/LHR"], ["1A2"]), airlines=names, bags=None),
        # the flight home crosses the date line and lands before it took off
        make_offer(700, "2027-03-04", "2027-03-14", back_times=("17:05", "16:00", 0), link="https://www.kiwi.com/?a=1"),
    )
    path = tmp_path / "offers.json"
    save_offers(path, make_store((REK, MON, offers), (LIM, MON, []), (NCE, TUE, None)), mode="live", now=NOW)
    loaded = load_offers(path, mode="live")
    assert _known(loaded, REK) == (MON, MON, offers, False)
    assert (_known(loaded, LIM), _known(loaded, NCE)) == ((MON, MON, (), False), (TUE, None, (), True))


def test_a_missing_file_is_an_empty_store(tmp_path: Path) -> None:
    store = load_offers(tmp_path / "offers.json", mode="live")
    assert store.trip_keys() == [] and store.record(REK) is None
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(("written", "read"), [("demo", "live"), ("mock", "live"), ("live", "mock"), ("demo", "mock")])
def test_offers_of_another_mode_are_refused(tmp_path: Path, written: Any, read: Any) -> None:
    path = tmp_path / "offers.json"
    save_offers(path, make_store((REK, MON, [APRIL])), mode=written, now=NOW)
    with pytest.raises(StateModeError, match="offers.json"):
        load_offers(path, mode=read)
    assert _known(load_offers(path, mode=written), REK) == (MON, MON, (APRIL,), False)


# ---- damaged files --------------------------------------------------------------------------------

# Each value breaks one rule only: the days and times lie between those that _document() holds.
_GONE = object()  # the key is missing
_NO_OBJECT = (None, 7, "x", [], ["usd"], {})
_NO_CODE = (_GONE, None, 7, "", "KE", "KEFF", "kef", "KÉF", ["KEF"])
_NO_TIME = (_GONE, None, 7, "", *(f"2027-06-04{rest}" for rest in ("", "T7:00", " 07:00", "T07:00:00", "T25:00")))
_NO_COUNT = (_GONE, None, -1, 0, 345.0, "345", True, [345])
_NO_RUN = (_GONE, 7, "", *(f"2027-01-19{rest}" for rest in ("", "T07:17Z", "T07:17:05", " 07:17:05Z", "T25:17:05Z")))
_NO_BAGS = (_GONE, 1, "100", {}, [], [1, 0], [1, 0, 0, 0], [1, 0, -1], [1, 0.0, 0], [True, 0, 0], [1, None, 0])
_NO_LINK = (_GONE, 7, "", "http://kiwi.com/u", "https://x.org/u", "https://kiwi.com.x.org/u", "https://kiwi.com/a b")
_FLIGHT = {
    "airline": ["PLAY"],
    "from": _NO_CODE,
    "to": _NO_CODE,
    "dep": (*_NO_TIME, "2027-04-31T07:00"),
    "arr": (*_NO_TIME, "2027-06-31T07:00"),
    "min": _NO_COUNT,
    "stops": (_GONE, None, "DUB", {}, [None], ["dub"], ["LGW/"], ["LGW/LHR/DUB"], [["DUB"]]),
    "by": (_GONE, None, "PLAY", {}, [None], [""], [" "], ["PLAY", "PLAY"], [["PLAY"]]),
}
_DAMAGE: dict[str, Sequence[Any]] = {
    "": _NO_OBJECT,
    "note": [None],
    "query": [_GONE, None, 7, "", "3f2a9c01b7d", "3f2a9c01b7de0", "3f2a9c01b7dx"],
    "tried": [*_NO_RUN, None, "2027-01-18T07:17:04Z"],  # the last one is a second before the answer
    "checked": [*_NO_RUN, None, "2027-01-20T16:17:13Z"],  # offers without an answer; a second after the last try
    "offers": [_GONE, None, {}, "x"],
    "offers.0.usd": _NO_COUNT,
    "offers.1": _NO_OBJECT,
    "offers.1.price": [489],
    "offers.1.bags": _NO_BAGS,
    "offers.1.link": _NO_LINK,
    "offers.1.out": [_GONE, *_NO_OBJECT],
    "offers.1.back": [_GONE, *_NO_OBJECT],
    **{f"offers.1.{way}.{key}": values for way in ("out", "back") for key, values in _FLIGHT.items()},
}


def _document() -> dict[str, Any]:
    """`trips` with two records: REK with two offers, answered on Monday and tried again on Wednesday, and LIM."""
    store = make_store((REK, MON, [APRIL, JUNE]), (REK, WED, None), (LIM, MON, []))
    return json.loads(json.dumps(store.to_doc()["trips"]))


def _load(folder: Path, trips: Any) -> OfferStore:
    """The store of a live file with these `trips`."""
    doc = {"mode": "live", "schema_version": 2, "trips": trips, "updated_at": WED}
    (folder / "offers.json").write_text(json.dumps(doc), encoding="utf-8")
    return load_offers(folder / "offers.json", mode="live")


@pytest.mark.parametrize(
    ("where", "value"),
    [
        pytest.param(where, value, id=f"{where}={'gone' if value is _GONE else json.dumps(value)}")
        for where, values in _DAMAGE.items()
        for value in values
    ],
)
def test_a_damaged_record_is_refused_with_its_trip(tmp_path: Path, where: str, value: Any) -> None:
    trips = _document()
    assert _known(_load(tmp_path, trips), REK) == (WED, MON, (APRIL, JUNE), True)
    *steps, last = ["REK:long_weekend", *(int(step) if step.isdigit() else step for step in where.split(".") if step)]
    parent: Any = trips
    for step in steps:
        parent = parent[step]
    if value is _GONE:
        del parent[last]
    else:
        parent[last] = value
    with pytest.raises(StateFileError, match="offers.json.*REK:long_weekend") as caught:
        _load(tmp_path, trips)
    assert caught.type is StateFileError


def test_five_offers_of_different_days_in_order_are_the_most(tmp_path: Path) -> None:
    trips = _document()
    april, june = trips["REK:long_weekend"]["offers"]
    days = [{**april, "out": {**april["out"], "dep": f"2027-04-0{day}T23:10"}} for day in range(1, 7)]
    too_early = {**june, "back": {**june["back"], "arr": "2027-06-02T22:05"}}  # back before it left
    for good in (days[:5], [april, june]):
        trips["REK:long_weekend"]["offers"] = good
        assert _load(tmp_path, trips).trip_keys() == ["LIM:break_8@spring-2027", "REK:long_weekend"]
    same_day = {**june, "out": april["out"]}  # with another day of the return
    for bad in (days, [june, april], [april, same_day], [april, too_early]):
        trips["REK:long_weekend"]["offers"] = bad
        with pytest.raises(StateFileError, match="REK:long_weekend"):
            _load(tmp_path, trips)


@pytest.mark.parametrize("key", ["REK", "", "REK:", "REK:weekend", "REK:break_8", "REK:long_weekend@spring-2027"])
def test_a_key_that_names_no_trip_is_refused(tmp_path: Path, key: str) -> None:
    with pytest.raises(StateFileError, match=f"trips.{key}:"):
        _load(tmp_path, {key: _document()["REK:long_weekend"]})


@pytest.mark.parametrize("trips", [None, [], ["REK:long_weekend"], 0, 7, "", "x", False])
def test_trips_that_are_no_object_are_refused(tmp_path: Path, trips: Any) -> None:
    with pytest.raises(StateFileError, match="offers.json"):
        _load(tmp_path, trips)


_JUNK = (None, True, 0, -1, 1, 460.0, float("nan"), "", " ", "x", "JFK", MON, [], [None], ["JFK"], [[]], {}, {"usd": 1})


def _places(node: Any) -> Iterator[tuple[Any, Any]]:
    """(container, key or index) of every value inside a JSON value."""
    inside = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
    for key, value in inside:
        yield node, key
        yield from _places(value)


def test_junk_anywhere_is_refused_or_kept_as_it_stands() -> None:
    rng, clean, kept = random.Random(20270120), _document(), 0
    for _ in range(3000):
        trips = deepcopy(clean)
        container, key = rng.choice(list(_places(trips["REK:long_weekend"])))
        change = rng.randrange(4)
        if change == 0:
            del container[key]
        elif change == 1 and isinstance(container, dict):
            container[f"{key}2"] = rng.choice(_JUNK)
        else:
            container[key] = rng.choice(_JUNK)
        try:
            store = OfferStore.from_doc({"trips": trips})
        except StateFileError as exc:
            assert "REK:long_weekend" in str(exc)
        else:
            assert json.dumps(store.to_doc(), sort_keys=True) == json.dumps({"trips": trips}, sort_keys=True)
            kept += 1
    assert 100 < kept < 1000


# ---- many runs ------------------------------------------------------------------------------------


def _rank(offer: dict[str, Any]) -> tuple[Any, ...]:
    return offer["usd"], offer["out"]["min"] + offer["back"]["min"], offer["out"]["dep"], offer["back"]["arr"]


def _random_answer(rng: random.Random) -> list[dict[str, Any]]:
    """Up to 24 offers as the file holds them. There are few days, prices and times, so many tie in a part of them."""
    offers = {}
    for _ in range(rng.randrange(25)):
        first = date(2027, 6, 3) + timedelta(days=rng.randrange(8))
        last = first + timedelta(days=rng.choice([3, 4]))
        out = {"from": rng.choice(["JFK", "EWR"]), "to": "KEF", "dep": f"{first}T{rng.choice(['08:00', '23:10'])}"}
        back = {"from": "RKV", "to": "JFK", "dep": f"{last}T10:00", "arr": f"{last}T{rng.choice(['21:55', '22:05'])}"}
        offer = {
            "usd": rng.choice([338, 361, 489]),
            "out": {**out, "arr": f"{last}T00:05", "min": rng.choice([345, 380]), "stops": ["LGW/LHR"], "by": []},
            "back": {**back, "min": rng.choice([375, 410]), "stops": [], "by": ["Icelandair", "Aerolíneas"]},
            "bags": rng.choice([None, [1, 0, 2]]),
            "link": rng.choice([None, f"https://kiwi.com/u/{rng.randrange(10**6)}"]),
        }
        offers[_rank(offer)] = offer
    return list(offers.values())


def _five_best(answer: list[dict[str, Any]]) -> list[dict[str, Any]]:
    days: dict[str, list[dict[str, Any]]] = {}
    for offer in answer:
        days.setdefault(offer["out"]["dep"][:10], []).append(offer)
    return sorted((min(same_day, key=_rank) for same_day in days.values()), key=_rank)[:5]


def _built(raw: dict[str, Any]) -> Offer:
    ways = [
        Flight(way["from"], way["to"], way["dep"], way["arr"], way["min"], tuple(way["stops"]), tuple(way["by"]))
        for way in (raw["out"], raw["back"])
    ]
    return Offer(raw["usd"], *ways, None if raw["bags"] is None else Bags(*raw["bags"]), raw["link"])


def test_random_runs_match_a_plain_dictionary(tmp_path: Path) -> None:
    rng, path, now, trips = random.Random(20270120), tmp_path / "offers.json", NOW, dict(TRIPS)
    model: dict[str, dict[str, Any]] = {}  # what `trips` of the file must hold
    for _ in range(100):
        now += timedelta(hours=rng.randrange(1, 30), seconds=rng.randrange(3600))
        at = iso_utc(now)
        for key in rng.sample(sorted(trips), rng.choice([0, 0, 0, 1, 2])):  # a rule of these trips changes
            trips[key] = replace(trips[key], query=f"{rng.getrandbits(48):012x}")
        universe = rng.sample(list(trips.values()), rng.randrange(12, 18))  # the others are gone
        queries = {trip.key: trip.query for trip in universe}

        store, before = load_offers(path, mode="live"), model
        model = {key: known for key, known in before.items() if queries.get(key) == known["query"]}
        assert store.prune(universe) == {key for key in before if key in queries and key not in model}
        for trip in rng.sample(universe, rng.randrange(7)):
            if rng.random() < 0.3:
                store.put_failure(trip, at)
                nothing = {"query": trip.query, "checked": None, "offers": []}
                model[trip.key] = {**nothing, **model.get(trip.key, {}), "tried": at}
            else:
                answer = _random_answer(rng)
                store.put_answer(trip, map(_built, answer), at)
                model[trip.key] = {"query": trip.query, "tried": at, "checked": at, "offers": _five_best(answer)}

        changed = model != before or not path.exists()
        assert save_offers(path, store, mode="live", now=now) is changed
        text = path.read_text(encoding="utf-8")
        assert json.loads(text)["trips"] == model
        loaded = load_offers(path, mode="live")
        assert [loaded.record(trip) for trip in universe] == [store.record(trip) for trip in universe]
        assert save_offers(path, loaded, mode="live", now=now + timedelta(hours=1)) is False
        assert path.read_text(encoding="utf-8") == text
