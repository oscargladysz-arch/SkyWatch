"""Alert candidate selection (ARCHITECTURE.md §8): VERIFIED, strict 3-5 nights, fresh, drop >= threshold."""

from __future__ import annotations

from datetime import timedelta

import pytest

from skywatch.alerts.ledger import AlertLedger, LedgerEntry
from skywatch.alerts.select import filter_new_deals, is_alert_candidate, select_candidates
from skywatch.timeutil import iso_utc
from tests.fixtures.engine.factory import NOW, make_scored, make_settings

SETTINGS = make_settings()


@pytest.mark.parametrize(("price", "expected"), [(800, True), (700, True), (801, False), (1000, False)])
def test_threshold_is_twenty_percent(price, expected):
    # median 1000: 800 -> 20.0 (alerts), 801 -> 19.9 (does not)
    assert is_alert_candidate(make_scored("JFK-BCN", price), SETTINGS) is expected


def test_warming_up_routes_never_alert():
    route = make_scored("JFK-BCN", 300, status="WARMING_UP", sample_days=6)
    route.drop_pct = 70.0  # even if something set a drop, warming routes are excluded
    assert not is_alert_candidate(route, SETTINGS)


def test_carried_forward_fares_do_not_alert():
    assert not is_alert_candidate(make_scored("JFK-BCN", 500, fresh=False), SETTINGS)


def test_flex_only_alerts_when_enabled():
    flex = make_scored("JFK-BCN", 500, nights=7)
    assert flex.fare.window == "flex"
    assert not is_alert_candidate(flex, SETTINGS)
    assert is_alert_candidate(flex, make_settings({"alerts": {"include_flex": True}}))


def test_strict_window_must_be_a_valid_3_to_5_night_round_trip():
    bad = make_scored("JFK-BCN", 500, nights=6, window="strict")  # mislabeled window
    assert not is_alert_candidate(bad, SETTINGS)
    for nights in (3, 4, 5):
        assert is_alert_candidate(make_scored("JFK-BCN", 500, nights=nights), SETTINGS)


def test_configurable_threshold():
    route = make_scored("JFK-BCN", 900)  # 10 % drop
    assert not is_alert_candidate(route, SETTINGS)
    assert is_alert_candidate(route, make_settings({"alerts": {"min_drop_pct": 10}}))


def test_candidates_sorted_by_drop_desc_then_price_then_key():
    routes = [
        make_scored("JFK-BCN", 700),  # 30 %
        make_scored("EWR-BCN", 600),  # 40 %
        make_scored("PHL-MAD", 700),  # 30 %
        make_scored("IAD-MAD", 950),  # not a candidate
        make_scored("BWI-MAD", 350, median=500.0),  # 30 %, cheaper
    ]
    assert [r.key for r in select_candidates(routes, SETTINGS)] == ["EWR-BCN", "BWI-MAD", "JFK-BCN", "PHL-MAD"]


def test_filter_new_deals_applies_the_ledger():
    deal = make_scored("JFK-BCN", 700)
    sent = LedgerEntry(
        route="JFK-BCN", depart_date=deal.fare.depart_date, return_date=deal.fare.return_date, price_usd=700,
        median=1000.0, drop_pct=30.0, sent_at=iso_utc(NOW - timedelta(hours=6)), channels=("telegram",),
    )
    other = make_scored("EWR-BCN", 600)
    assert filter_new_deals([other, deal], AlertLedger([sent]), SETTINGS.alerts, now=NOW) == [other]
    cheaper = make_scored("JFK-BCN", 665)  # exactly 5 % below 700
    assert filter_new_deals([cheaper], AlertLedger([sent]), SETTINGS.alerts, now=NOW) == [cheaper]
