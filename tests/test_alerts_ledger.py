"""Alert dedup ledger (ARCHITECTURE.md §6.2, §8): cooldown, re-arm, release, scopes, pruning, I/O."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta

import pytest

from skywatch.alerts.ledger import AlertLedger, LedgerEntry, entries_for_deals, load_ledger, save_ledger
from skywatch.config import AlertSettings
from skywatch.history.statefile import StateModeError
from skywatch.timeutil import iso_utc
from tests.fixtures.engine.factory import NOW, make_scored

ALERTS = AlertSettings()  # cooldown 72 h, re-arm 5 %, scope "route", retention 30 days
DEP, RET = "2027-01-14", "2027-01-18"


def entry(route="JFK-BCN", price=500, *, hours_ago=0.0, depart=DEP, ret=RET, channels=("telegram",)) -> LedgerEntry:
    return LedgerEntry(
        route=route, depart_date=depart, return_date=ret, price_usd=price, median=800.0, drop_pct=37.5,
        sent_at=iso_utc(NOW - timedelta(hours=hours_ago)), channels=tuple(channels),
    )


def allowed(ledger: AlertLedger, price: int, *, route="JFK-BCN", depart=DEP, ret=RET, alerts=ALERTS, now=NOW) -> bool:
    return ledger.should_alert(route, depart_date=depart, return_date=ret, price_usd=price, now=now, alerts=alerts)


def test_empty_ledger_allows_everything():
    assert allowed(AlertLedger(), 999)


@pytest.mark.parametrize(("hours_ago", "is_allowed"), [(0, False), (10, False), (71.99, False), (72, True), (200, True)])
def test_cooldown_72h_then_release(hours_ago, is_allowed):
    ledger = AlertLedger([entry(price=500, hours_ago=hours_ago)])
    assert allowed(ledger, 500) is is_allowed


@pytest.mark.parametrize(("price", "is_allowed"), [(476, False), (475, True), (400, True), (500, False), (600, False)])
def test_rearm_requires_five_percent_cheaper(price, is_allowed):
    ledger = AlertLedger([entry(price=500, hours_ago=1)])
    assert allowed(ledger, price) is is_allowed


def test_rearm_threshold_is_exact_for_fractional_limits():
    ledger = AlertLedger([entry(price=333, hours_ago=1)])  # 333 * 0.95 = 316.35
    assert allowed(ledger, 316)
    assert not allowed(ledger, 317)


def test_most_recent_alert_sets_the_rearm_price():
    ledger = AlertLedger([entry(price=500, hours_ago=48), entry(price=470, hours_ago=24)])
    assert not allowed(ledger, 460)  # needs <= 446.5
    assert allowed(ledger, 446)


def test_scope_route_ignores_dates():
    ledger = AlertLedger([entry(price=500, hours_ago=1)])
    assert not allowed(ledger, 499, depart="2027-02-04", ret="2027-02-08")
    assert allowed(ledger, 499, route="EWR-BCN")


def test_scope_route_dates_keys_on_route_and_dates():
    alerts = replace(ALERTS, cooldown_scope="route_dates")
    ledger = AlertLedger([entry(price=500, hours_ago=1)])
    assert not allowed(ledger, 499, alerts=alerts)  # same route + dates
    assert allowed(ledger, 499, depart="2027-02-04", ret="2027-02-08", alerts=alerts)  # other dates
    assert allowed(ledger, 475, alerts=alerts)  # re-armed


def test_unknown_scope_is_rejected():
    with pytest.raises(ValueError):
        AlertLedger([entry()]).last_alert("JFK-BCN", depart_date=DEP, return_date=RET, now=NOW, cooldown_hours=72, scope="nation")


def test_prune_after_retention_days():
    ledger = AlertLedger([entry(hours_ago=24 * 30), entry(route="EWR-BCN", hours_ago=24 * 29.9), entry(route="PHL-BCN", hours_ago=24 * 45)])
    assert ledger.prune(NOW, 30) == 2
    assert [e.route for e in ledger.entries] == ["EWR-BCN"]


def test_entries_are_sorted_by_sent_at_then_route():
    ledger = AlertLedger([entry(route="PHL-BCN", hours_ago=1), entry(route="EWR-BCN", hours_ago=1), entry(route="JFK-BCN", hours_ago=5)])
    assert [e.route for e in ledger.entries] == ["JFK-BCN", "EWR-BCN", "PHL-BCN"]


def test_entries_for_deals():
    deal = make_scored("JFK-BCN", 560, median=800.0, depart=DEP)
    (e,) = entries_for_deals([deal], now=NOW, channels=["telegram", "email"])
    assert e.to_dict() == {
        "route": "JFK-BCN",
        "depart_date": DEP,
        "return_date": RET,
        "price_usd": 560,
        "median": 800.0,
        "drop_pct": 30.0,
        "sent_at": "2026-11-29T12:00:00Z",
        "channels": ["email", "telegram"],
    }


def test_save_load_round_trip_one_entry_per_line(tmp_path):
    path = tmp_path / "alerts_sent.json"
    ledger = AlertLedger([entry(route="PHL-BCN", hours_ago=1), entry(route="JFK-BCN", hours_ago=2)])
    assert save_ledger(path, ledger, mode="live", now=NOW) is True
    text = path.read_text()
    doc = json.loads(text)
    assert doc["mode"] == "live" and doc["schema_version"] == 1
    assert [e["route"] for e in doc["entries"]] == ["JFK-BCN", "PHL-BCN"]
    assert sum(1 for ln in text.splitlines() if ln.startswith('{"channels"')) == 2
    loaded = load_ledger(path, mode="live")
    assert loaded.entries == ledger.entries
    assert save_ledger(path, loaded, mode="live", now=NOW + timedelta(hours=6)) is False


def test_live_run_refuses_a_demo_ledger(tmp_path):
    path = tmp_path / "alerts_sent.json"
    save_ledger(path, AlertLedger([entry()]), mode="demo", now=NOW)
    with pytest.raises(StateModeError):
        load_ledger(path, mode="live")


def test_malformed_entries_are_skipped(tmp_path):
    path = tmp_path / "alerts_sent.json"
    path.write_text(json.dumps({
        "schema_version": 1, "mode": "live", "updated_at": "2026-11-29T00:00:00Z",
        "entries": [entry().to_dict(), {"route": "JFK-BCN"}, {"route": "EWR-BCN", "price_usd": 1, "sent_at": "garbage"}],
    }))
    assert len(load_ledger(path, mode="live")) == 1
