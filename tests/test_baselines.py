"""The daily prices of every trip (ARCHITECTURE.md §6.2, §7.1): samples, the numbers of the earlier days, the window
of days, and the file."""

from __future__ import annotations

import json
import math
import random
from dataclasses import replace
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from skywatch.history.baselines import BaselineStore, load_baselines, save_baselines
from skywatch.history.statefile import StateFileError, StateModeError
from skywatch.trips import Trip, trip_universe
from tests.fixtures.core import NOW, RUN_DAY, make_ctx, small_catalog

TRIPS = {trip.key: trip for trip in trip_universe(small_catalog(), make_ctx(NOW.date()))}
REK, LIM, TYO = (TRIPS[key] for key in ("REK:long_weekend", "LIM:break_8@spring-2027", "TYO:break_11@spring-2027"))
REK_CHANGED = replace(REK, query="0123456789ab")  # the same trip after a change of its rules
REK_SERIES = {
    "2026-12-08": 461,
    "2026-12-15": 468,
    "2026-12-22": 452,
    "2026-12-29": 471,
    "2027-01-06": 449,
    "2027-01-13": 455,
}
LIM_SERIES = {"2027-01-06": 631, "2027-01-17": 598}


def _store(*series: tuple[Trip, dict[str, int]], window_days: int = 180) -> BaselineStore:
    store = BaselineStore(window_days)
    for trip, days in series:
        for day, price in days.items():
            store.observe(trip, day, price)
    return store


# ---- samples --------------------------------------------------------------------------------------


def test_a_day_keeps_its_lowest_price() -> None:
    store = BaselineStore()
    changed = [store.observe(REK, RUN_DAY, price) for price in (500, 480, 520, 480, 479)]
    assert changed == [True, True, False, False, True]
    assert store.series(REK) == {RUN_DAY: 479}


def test_every_trip_has_its_own_series() -> None:
    other = TRIPS["REK:break_8@spring-2027"]
    store = _store((REK, {RUN_DAY: 338}), (other, {RUN_DAY: 700}))
    assert (store.series(REK), store.series(other), store.series(LIM)) == ({RUN_DAY: 338}, {RUN_DAY: 700}, {})
    assert store.trip_keys() == ["REK:break_8@spring-2027", "REK:long_weekend"]


@pytest.mark.parametrize("day", ["2027-13-01", "2027-02-29", "2027-1-20", "20270120", "2027-W03-3", "", None])
def test_a_bad_day_is_refused(day: Any) -> None:
    with pytest.raises(ValueError):
        BaselineStore().observe(REK, day, 338)


@pytest.mark.parametrize("price", [0, -5, 338.0, True, None, "338"])
def test_a_bad_price_is_refused(price: Any) -> None:
    with pytest.raises(ValueError):
        BaselineStore().observe(REK, RUN_DAY, price)


def test_a_series_is_a_copy_in_the_order_of_the_days() -> None:
    store = _store((REK, {"2027-01-13": 500, "2026-12-08": 510, "2027-01-06": 490}))
    series = store.series(REK)
    assert list(series) == ["2026-12-08", "2027-01-06", "2027-01-13"]
    series[RUN_DAY] = 1
    assert RUN_DAY not in store.series(REK)


def test_a_price_under_another_query_starts_the_series_again() -> None:
    store = _store((REK, {**REK_SERIES, RUN_DAY: 338}), (LIM, LIM_SERIES))
    assert store.observe(REK_CHANGED, RUN_DAY, 500) is True  # the 338 of today belongs to the old query
    assert store.series(REK_CHANGED) == {RUN_DAY: 500}
    assert (store.series(REK), store.series(LIM)) == ({}, LIM_SERIES)


def test_reading_gives_nothing_for_another_query() -> None:
    store = _store((REK, REK_SERIES))
    assert (store.series(REK_CHANGED), store.prior_values(REK_CHANGED, RUN_DAY)) == ({}, [])
    assert (store.stats(REK_CHANGED, RUN_DAY), store.sample_days(REK_CHANGED, RUN_DAY)) == (None, 0)
    assert store.series(REK) == REK_SERIES


# ---- the numbers of the earlier days --------------------------------------------------------------


@pytest.mark.parametrize(
    ("prices", "median", "p25", "low", "high"),
    [
        ([500], 500.0, 500.0, 500, 500),
        ([631, 598], 614.5, 606.3, 598, 631),  # p25 606.25
        ([430, 400, 420, 410], 415.0, 407.5, 400, 430),
        ([461, 468, 452, 471, 449, 455], 458.0, 452.8, 449, 471),  # p25 452.75
        ([305, 300, 340, 302, 301, 309, 303], 303.0, 301.5, 300, 340),
        ([900, 300, 300, 300], 300.0, 300.0, 300, 900),
    ],
)
def test_median_p25_min_max_and_days(prices: list[int], median: float, p25: float, low: int, high: int) -> None:
    store = _store((REK, {f"2027-01-{day:02}": price for day, price in enumerate(prices, start=1)}))
    numbers = {"median": median, "p25": p25, "min": low, "max": high, "sample_days": len(prices)}
    assert store.stats(REK, RUN_DAY) == numbers


def test_only_the_days_before_today_count() -> None:
    store = _store((REK, {**REK_SERIES, RUN_DAY: 338, "2027-01-21": 900}))
    assert store.prior_values(REK, RUN_DAY) == [461, 468, 452, 471, 449, 455]
    assert store.stats(REK, RUN_DAY) == {"median": 458.0, "p25": 452.8, "min": 449, "max": 471, "sample_days": 6}
    assert store.sample_days(REK, RUN_DAY) == 6
    # a day later the price of today is one of the earlier ones
    assert store.stats(REK, "2027-01-21") == {"median": 455.0, "p25": 450.5, "min": 338, "max": 471, "sample_days": 7}


def test_without_an_earlier_day_there_are_no_numbers() -> None:
    store = _store((REK, {RUN_DAY: 338}))
    assert (store.stats(REK, RUN_DAY), store.sample_days(REK, RUN_DAY)) == (None, 0)
    assert store.stats(TYO, RUN_DAY) is None


# ---- the window of days ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("window_days", "dropped", "kept"),
    [(180, "2026-07-24", "2026-07-25"), (7, "2027-01-13", "2027-01-14"), (2, "2027-01-18", "2027-01-19")],
)
def test_the_window_ends_today_and_counts_today(window_days: int, dropped: str, kept: str) -> None:
    store = _store((REK, {dropped: 400, kept: 450, RUN_DAY: 338}), window_days=window_days)
    assert store.trim(RUN_DAY, [REK]) == 1
    assert store.series(REK) == {kept: 450, RUN_DAY: 338}


def test_trim_drops_gone_trips_other_queries_and_empty_series() -> None:
    gone = TRIPS["FUN:break_11@spring-2027"]
    store = _store((REK, REK_SERIES), (LIM, LIM_SERIES), (gone, {RUN_DAY: 900}), (TYO, {"2026-01-01": 1200}))
    universe = [TYO, REK_CHANGED, LIM, TRIPS["NCE:break_8@spring-2027"]]
    assert store.trim(RUN_DAY, universe) == 8  # six of REK, one of the gone trip, one past the window
    assert (store.trip_keys(), store.series(LIM)) == (["LIM:break_8@spring-2027"], LIM_SERIES)
    assert store.trim(RUN_DAY, universe) == 0


@pytest.mark.parametrize("window_days", [0, -1])
def test_a_window_holds_at_least_one_day(window_days: int) -> None:
    with pytest.raises(ValueError):
        BaselineStore(window_days)


# ---- the file -------------------------------------------------------------------------------------


def test_the_file_has_one_line_per_trip(tmp_path: Path) -> None:
    path = tmp_path / "history" / "trip_baselines.json"
    rek, lim = replace(REK, query="3f2a9c01b7de"), replace(LIM, query="00c1d2e3f4a5")
    assert save_baselines(path, _store((rek, {**REK_SERIES, RUN_DAY: 338}), (lim, LIM_SERIES)), mode="live", now=NOW)
    assert path.read_text(encoding="utf-8").splitlines() == [
        "{",
        '"mode":"live",',
        '"schema_version":2,',
        '"trips":{',
        '"LIM:break_8@spring-2027":{"query":"00c1d2e3f4a5","series":{"2027-01-06":631,"2027-01-17":598},'
        '"stats":{"max":631,"median":614.5,"min":598,"p25":606.3,"sample_days":2}},',
        '"REK:long_weekend":{"query":"3f2a9c01b7de","series":{"2026-12-08":461,"2026-12-15":468,"2026-12-22":452,'
        '"2026-12-29":471,"2027-01-06":449,"2027-01-13":455,"2027-01-20":338},'
        '"stats":{"max":471,"median":455.0,"min":338,"p25":450.5,"sample_days":7}}',
        "},",
        '"updated_at":"2027-01-20T16:17:12Z",',
        '"window_days":180',
        "}",
    ]


def test_only_the_samples_and_their_query_are_read(tmp_path: Path) -> None:
    path = tmp_path / "trip_baselines.json"
    save_baselines(path, _store((REK, REK_SERIES), window_days=30), mode="live", now=NOW)
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["trips"][REK.key]["stats"] = {"median": 1.0}
    path.write_text(json.dumps(doc), encoding="utf-8")
    store = load_baselines(path, mode="live", window_days=90)
    assert (store.window_days, store.series(REK), store.series(REK_CHANGED)) == (90, REK_SERIES, {})
    assert store.sample_days(REK, RUN_DAY) == 6


def test_malformed_trips_and_samples_are_skipped() -> None:
    samples = {"2027-01-13": 455, "yesterday": 1, "2027-01-12": -5, "2027-01-11": "x", "2027-01-10": 4.5, "2027-1-9": 4}
    store = BaselineStore.from_doc(
        {
            "trips": {
                REK.key: {"query": REK.query, "series": samples},
                LIM.key: {"series": LIM_SERIES},  # whose prices these are is not known
                TYO.key: {"query": TYO.query, "stats": {}},
                "NCE:break_8@spring-2027": [1, 2],
            }
        }
    )
    assert store.trip_keys() == ["REK:long_weekend"]
    assert store.series(REK) == {"2027-01-13": 455}


@pytest.mark.parametrize("trips", [None, [], [1], 0, 7, "", "x", False])
def test_trips_that_are_no_object_are_refused(tmp_path: Path, trips: Any) -> None:
    path = tmp_path / "trip_baselines.json"
    path.write_text(json.dumps({"schema_version": 2, "mode": "live", "trips": trips}), encoding="utf-8")
    with pytest.raises(StateFileError, match="trip_baselines.json"):
        load_baselines(path, mode="live")


def test_a_missing_file_is_an_empty_store(tmp_path: Path) -> None:
    assert load_baselines(tmp_path / "trip_baselines.json", mode="live").trip_keys() == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(("written", "read"), [("demo", "live"), ("mock", "live"), ("live", "demo")])
def test_prices_of_another_mode_are_refused(tmp_path: Path, written: Any, read: Any) -> None:
    path = tmp_path / "trip_baselines.json"
    save_baselines(path, _store((LIM, LIM_SERIES)), mode=written, now=NOW)
    with pytest.raises(StateModeError, match="trip_baselines.json"):
        load_baselines(path, mode=read)
    assert load_baselines(path, mode=written).series(LIM) == LIM_SERIES


# ---- many runs ------------------------------------------------------------------------------------


def _numbers(prices: list[int]) -> dict[str, Any] | None:
    """The quartiles lie on straight lines between the sorted prices; computed in fractions, rounded half up."""
    if not prices:
        return None
    ordered = sorted(prices)

    def at(quarters: int) -> float:
        place = Fraction(quarters * (len(ordered) - 1), 4)
        below, above = ordered[math.floor(place)], ordered[math.ceil(place)]
        return math.floor((below + (place - math.floor(place)) * (above - below)) * 10 + Fraction(1, 2)) / 10

    return {"median": at(2), "p25": at(1), "min": ordered[0], "max": ordered[-1], "sample_days": len(ordered)}


def test_random_runs_match_a_plain_dictionary(tmp_path: Path) -> None:
    rng, path, day, trips = random.Random(20270120), tmp_path / "trip_baselines.json", NOW.date(), dict(TRIPS)
    model: dict[str, dict[str, Any]] = {}  # what `trips` of the file must hold, without the stats
    for _ in range(80):
        day += timedelta(days=rng.choice([0, 1, 1, 2]))
        today, first = day.isoformat(), (day - timedelta(days=19)).isoformat()
        for key in rng.sample(sorted(trips), rng.choice([0, 0, 0, 1])):  # a rule of this trip changes
            trips[key] = replace(trips[key], query=f"{rng.getrandbits(48):012x}")
        universe = rng.sample(list(trips.values()), rng.choice([16, 17]))  # at times one is gone

        store = load_baselines(path, mode="live", window_days=20)
        for trip in rng.sample(universe, 8):
            price, known = rng.randrange(300, 330), model.get(trip.key)
            store.observe(trip, today, price)
            series = dict(known["series"]) if known is not None and known["query"] == trip.query else {}
            model[trip.key] = {"query": trip.query, "series": {**series, today: min(price, series.get(today, price))}}
        store.trim(today, universe)
        queries = {trip.key: trip.query for trip in universe}
        model = {
            key: {"query": known["query"], "series": {d: price for d, price in known["series"].items() if d >= first}}
            for key, known in model.items()
            if queries.get(key) == known["query"] and max(known["series"]) >= first
        }

        save_baselines(path, store, mode="live", now=NOW)
        text = path.read_text(encoding="utf-8")
        assert json.loads(text)["trips"] == {
            key: {**known, "stats": _numbers(list(known["series"].values()))} for key, known in model.items()
        }
        loaded = load_baselines(path, mode="live", window_days=20)
        for trip in universe:
            series = model[trip.key]["series"] if trip.key in model else {}
            assert loaded.series(trip) == series
            assert loaded.stats(trip, today) == _numbers([price for d, price in series.items() if d < today])
        assert save_baselines(path, loaded, mode="live", now=NOW + timedelta(hours=1)) is False
        assert path.read_text(encoding="utf-8") == text
