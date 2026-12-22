"""Alert candidates and new deals (ARCHITECTURE.md §8): the candidate rule, their order and the cooldown filter."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from skywatch.alerts.ledger import AlertLedger, LedgerEntry
from skywatch.alerts.select import filter_new_deals, is_alert_candidate, select_candidates
from skywatch.timeutil import iso_utc
from tests.fixtures.core import NOW, make_settings
from tests.fixtures.engine.factory import make_scored

SETTINGS = make_settings()
REK = "REK:long_weekend"
LIM = "LIM:break_8@spring-2027"
NCE = "NCE:break_8@spring-2027"
TYO = "TYO:break_11@postgrad-2027"


def sent(
    key: str, price: int, *, hours_ago: float = 1.0, depart: str = "2027-06-03", ret: str = "2027-06-06"
) -> LedgerEntry:
    return LedgerEntry(
        trip=key,
        depart_date=depart,
        return_date=ret,
        price_usd=price,
        median=458.0,
        drop_pct=26.2,
        sent_at=iso_utc(NOW - timedelta(hours=hours_ago)),
        channels=("telegram",),
    )


# ---- the candidate rule -----------------------------------------------------------------------------------------


def test_a_fresh_verified_fare_far_below_its_usual_price_is_a_candidate():
    trip = make_scored()  # 338 against a usual price of 458.0
    assert (trip.status, trip.fresh, trip.drop_pct, trip.tier) == ("VERIFIED", True, 26.2, "GREAT_DEAL")
    assert is_alert_candidate(trip, SETTINGS)


@pytest.mark.parametrize(
    ("price", "drop", "expected"),
    [
        (1400, 30.0, True),
        (1600, 20.0, True),
        (1601, 20.0, True),  # 19.95: the rounded drop counts
        (1602, 19.9, False),
        (2000, 0.0, False),
        (2600, -30.0, False),
    ],
)
def test_the_drop_must_reach_twenty_percent(price, drop, expected):
    trip = make_scored(REK, price, median=2000.0)
    assert trip.drop_pct == drop
    assert is_alert_candidate(trip, SETTINGS) is expected


def test_the_threshold_follows_min_drop_pct():
    thirty = make_settings({"alerts": {"min_drop_pct": 30}})
    assert not is_alert_candidate(make_scored(), thirty)  # 26.2
    assert is_alert_candidate(make_scored(REK, 700, median=1000.0), thirty)  # 30.0


def test_only_verified_trips_alert():
    deal = make_scored(REK, 200)  # drop 56.3
    assert is_alert_candidate(deal, SETTINGS)
    assert not is_alert_candidate(replace(deal, status="WARMING_UP"), SETTINGS)
    warming = make_scored(REK, 200, sample_days=2)
    assert (warming.status, warming.drop_pct) == ("WARMING_UP", None)
    assert not is_alert_candidate(warming, SETTINGS)
    assert not is_alert_candidate(make_scored(REK, None), SETTINGS)  # NO_DATA, no fare


def test_a_fare_from_an_earlier_run_does_not_alert():
    stale = make_scored(REK, 200, fresh=False)
    assert (stale.status, stale.fresh, stale.drop_pct) == ("VERIFIED", False, 56.3)
    assert not is_alert_candidate(stale, SETTINGS)


@pytest.mark.parametrize("key", [REK, LIM, TYO])
def test_all_three_trip_types_alert(key):
    assert is_alert_candidate(make_scored(key, 600, median=1000.0), SETTINGS)


def test_candidates_are_sorted_by_drop_then_price_then_trip_key():
    rek = make_scored(REK, 300, median=600.0)  # 50.0
    lim = make_scored(LIM, 400, median=800.0)  # 50.0, dearer
    nce = make_scored(NCE, 300, median=600.0)  # 50.0, same price as REK, smaller key
    tyo = make_scored(TYO, 900, median=1500.0)  # 40.0
    below = make_scored("REK:break_11@postgrad-2027", 810, median=1000.0)  # 19.0
    warming = make_scored("FUN:break_11@spring-2027", 100, sample_days=1)
    picked = select_candidates([tyo, below, lim, rek, warming, nce], SETTINGS)
    assert [trip.key for trip in picked] == [NCE, REK, LIM, TYO]


def test_no_candidates():
    assert select_candidates([], SETTINGS) == []
    assert select_candidates([make_scored(REK, 450)], SETTINGS) == []  # drop 1.7


# ---- new deals --------------------------------------------------------------------------------------------------


def test_the_ledger_holds_back_a_trip_alerted_within_the_cooldown_and_keeps_the_order():
    nce = make_scored(NCE, 560, median=800.0)  # 30.0
    rek = make_scored()
    lim = make_scored(LIM, 400, median=800.0)  # 50.0
    ledger = AlertLedger([sent(REK, 338)])
    new = filter_new_deals([nce, rek, lim], ledger, SETTINGS.alerts, now=NOW)
    assert [trip.key for trip in new] == [NCE, LIM]
    assert filter_new_deals([lim, nce], ledger, SETTINGS.alerts, now=NOW) == [lim, nce]


def test_the_ledger_reads_the_key_dates_and_price_of_the_fare():
    rek = make_scored()  # 2027-06-03 to 2027-06-06 at 338
    other_dates = AlertLedger([sent(REK, 338, depart="2027-06-10", ret="2027-06-13")])
    by_dates = make_settings({"alerts": {"cooldown_scope": "route_dates"}}).alerts
    assert filter_new_deals([rek], other_dates, by_dates, now=NOW) == [rek]
    assert filter_new_deals([rek], other_dates, SETTINGS.alerts, now=NOW) == []
    rearmed = AlertLedger([sent(REK, 356)])  # 356 * 0.95 = 338.2
    assert filter_new_deals([rek], rearmed, SETTINGS.alerts, now=NOW) == [rek]


def test_a_trip_without_a_fare_is_never_a_new_deal():
    assert filter_new_deals([make_scored(REK, None)], AlertLedger(), SETTINGS.alerts, now=NOW) == []
