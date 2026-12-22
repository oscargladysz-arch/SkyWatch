"""The alert ledger alerts_sent.json (ARCHITECTURE.md §6.2, §8): cooldown, re-arm, entries, pruning and the file."""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from pathlib import Path

import pytest

from skywatch.alerts.ledger import (
    COOLDOWN_SCOPES,
    AlertLedger,
    LedgerEntry,
    entries_for_deals,
    load_ledger,
    save_ledger,
)
from skywatch.config import AlertSettings, Secrets
from skywatch.engine import process_run
from skywatch.history.statefile import StateFileError, StateModeError
from skywatch.paths import state_paths
from skywatch.timeutil import iso_utc
from tests.fixtures.core import NOW, RUN_AT, make_ctx, make_offer, make_settings, make_store, make_trip, small_catalog
from tests.fixtures.engine.factory import FakeNotifier, make_ingest, make_scored, small_scenario

REK = "REK:long_weekend"
LIM = "LIM:break_8@spring-2027"
JUNE_3, JUNE_6 = "2027-06-03", "2027-06-06"
REK_ENTRY = {
    "trip": REK,
    "depart_date": JUNE_3,
    "return_date": JUNE_6,
    "price_usd": 338,
    "median": 458.0,
    "drop_pct": 26.2,
    "sent_at": "2027-01-20T16:17:12Z",
    "channels": ["telegram"],
}


def entry(
    trip: str = REK,
    *,
    hours_ago: float = 1.0,
    price: int = 338,
    depart: str = JUNE_3,
    ret: str = JUNE_6,
    channels: tuple[str, ...] = ("telegram",),
) -> LedgerEntry:
    return LedgerEntry(
        trip=trip,
        depart_date=depart,
        return_date=ret,
        price_usd=price,
        median=458.0,
        drop_pct=26.2,
        sent_at=iso_utc(NOW - timedelta(hours=hours_ago)),
        channels=channels,
    )


def alerts(**overrides: object) -> AlertSettings:
    return make_settings({"alerts": overrides}).alerts


def should_alert(
    ledger: AlertLedger,
    price: int,
    *,
    settings: AlertSettings | None = None,
    trip: str = REK,
    depart: str = JUNE_3,
    ret: str = JUNE_6,
) -> bool:
    return ledger.should_alert(
        trip, depart_date=depart, return_date=ret, price_usd=price, now=NOW, alerts=settings or alerts()
    )


# ---- cooldown and re-arm ----------------------------------------------------------------------------------------


def test_the_cooldown_is_keyed_by_trip():
    assert COOLDOWN_SCOPES == ("route", "route_dates")
    ledger = AlertLedger([entry(hours_ago=71)])
    assert not should_alert(ledger, 338)
    assert not should_alert(ledger, 338, depart="2027-06-10", ret="2027-06-13")  # other dates, same trip
    assert should_alert(ledger, 338, trip=LIM)
    assert should_alert(AlertLedger(), 338)


def test_the_cooldown_lasts_cooldown_hours():
    assert not should_alert(AlertLedger([entry(hours_ago=72 - 1 / 3600)]), 338)
    assert should_alert(AlertLedger([entry(hours_ago=72)]), 338)
    short = alerts(cooldown_hours=24)
    assert should_alert(AlertLedger([entry(hours_ago=24)]), 338, settings=short)
    assert not should_alert(AlertLedger([entry(hours_ago=23)]), 338, settings=short)


def test_the_route_dates_scope_keys_the_cooldown_by_trip_and_dates():
    by_dates = alerts(cooldown_scope="route_dates")
    ledger = AlertLedger([entry()])
    assert not should_alert(ledger, 338, settings=by_dates)
    assert should_alert(ledger, 338, settings=by_dates, depart="2027-06-10", ret="2027-06-13")
    assert should_alert(ledger, 338, settings=by_dates, ret="2027-06-07")


def test_a_price_five_percent_below_the_last_alert_alerts_again():
    ledger = AlertLedger([entry(price=338)])  # 338 * 0.95 = 321.1
    assert should_alert(ledger, 321)
    assert not should_alert(ledger, 322)
    assert not should_alert(ledger, 338)
    exactly = AlertLedger([entry(price=400)])
    assert should_alert(exactly, 380)
    assert not should_alert(exactly, 381)


def test_the_rearm_price_is_compared_in_exact_decimal_arithmetic():
    # 500 * (1 - 7 / 100) is 464.99999999999994 in binary floating point, but exactly 465.
    ledger = AlertLedger([entry(price=500)])
    seven = alerts(rearm_drop_pct=7)
    assert should_alert(ledger, 465, settings=seven)
    assert not should_alert(ledger, 466, settings=seven)
    half = alerts(rearm_drop_pct=2.5)  # 400 * 0.975 = 390
    assert should_alert(AlertLedger([entry(price=400)]), 390, settings=half)
    assert not should_alert(AlertLedger([entry(price=400)]), 391, settings=half)


def test_the_newest_entry_sets_the_rearm_price():
    newest, older = entry(price=338, hours_ago=2), entry(price=400, hours_ago=50)
    for ledger in (AlertLedger([newest, older]), AlertLedger([older, newest])):
        assert ledger.last_alert(REK, depart_date=JUNE_3, return_date=JUNE_6, scope="route") == newest
        assert not should_alert(ledger, 330)  # below 400 * 0.95 = 380, above 338 * 0.95 = 321.1
        assert should_alert(ledger, 321)


def test_last_alert_finds_the_newest_entry_of_the_scope_at_any_age():
    june_3 = entry(hours_ago=500, price=410)
    june_10 = entry(hours_ago=300, price=420, depart="2027-06-10", ret="2027-06-13")
    ledger = AlertLedger([june_3, june_10, entry(LIM, hours_ago=1)])
    assert ledger.last_alert(REK, depart_date=JUNE_3, return_date=JUNE_6, scope="route") == june_10
    assert ledger.last_alert(REK, depart_date=JUNE_3, return_date=JUNE_6, scope="route_dates") == june_3
    assert ledger.last_alert(REK, depart_date="2027-06-17", return_date="2027-06-20", scope="route_dates") is None
    assert ledger.last_alert("TYO:break_11@spring-2027", depart_date=JUNE_3, return_date=JUNE_6, scope="route") is None
    with pytest.raises(ValueError, match="cooldown scope"):
        ledger.last_alert(REK, depart_date=JUNE_3, return_date=JUNE_6, scope="trip")


# ---- entries ----------------------------------------------------------------------------------------------------


def test_every_sent_deal_gets_an_entry():
    lim = make_scored(LIM, 400, median=800.0)
    entries = entries_for_deals([make_scored(), lim], now=NOW, channels=["telegram", "email"])
    assert entries[0].to_dict() == {**REK_ENTRY, "channels": ["email", "telegram"]}
    assert entries[1].to_dict() == {
        "trip": LIM,
        "depart_date": "2027-03-04",
        "return_date": "2027-03-11",
        "price_usd": 400,
        "median": 800.0,
        "drop_pct": 50.0,
        "sent_at": "2027-01-20T16:17:12Z",
        "channels": ["email", "telegram"],
    }


def test_no_entry_without_a_channel_that_sent():
    assert entries_for_deals([make_scored()], now=NOW, channels=[]) == []


def test_a_trip_that_is_not_a_deal_gets_no_entry(caplog):
    caplog.set_level(logging.WARNING)
    warming = make_scored(LIM, 400, sample_days=2)
    no_fare = make_scored("TYO:break_11@spring-2027", None)
    entries = entries_for_deals([warming, no_fare, make_scored()], now=NOW, channels=["telegram"])
    assert [e.trip for e in entries] == [REK]
    assert f"{LIM} is not a deal" in caplog.text
    assert "TYO:break_11@spring-2027 is not a deal" in caplog.text


def test_an_entry_round_trips_through_its_dict():
    item = entry()
    assert LedgerEntry.from_dict(item.to_dict()) == item
    assert item.sort_key() == (item.sent_at, REK, JUNE_3, JUNE_6)


def test_from_dict_normalizes_the_time_and_sorts_the_channels():
    raw = {**REK_ENTRY, "sent_at": "2027-01-20T11:17:12-05:00", "channels": ["telegram", "email"], "median": 458}
    item = LedgerEntry.from_dict(raw)
    assert (item.sent_at, item.channels, item.median) == ("2027-01-20T16:17:12Z", ("email", "telegram"), 458.0)


@pytest.mark.parametrize("name", list(REK_ENTRY))
def test_from_dict_refuses_an_entry_without_a_field(name):
    with pytest.raises(KeyError):
        LedgerEntry.from_dict({key: value for key, value in REK_ENTRY.items() if key != name})


@pytest.mark.parametrize(
    "change",
    [
        {"trip": ""},
        {"trip": 7},
        {"depart_date": "2027-06-31"},
        {"return_date": "June 6"},
        {"price_usd": "338"},
        {"price_usd": 338.5},
        {"price_usd": True},
        {"median": None},
        {"drop_pct": "26.2"},
        {"sent_at": "yesterday"},
        {"sent_at": None},
        {"channels": "telegram"},
        {"channels": ["telegram", 1]},
    ],
)
def test_from_dict_refuses_a_bad_value(change):
    with pytest.raises(ValueError):
        LedgerEntry.from_dict({**REK_ENTRY, **change})


def test_from_dict_refuses_what_is_not_a_mapping():
    with pytest.raises(ValueError):
        LedgerEntry.from_dict(["REK:long_weekend"])  # type: ignore[arg-type]


def test_from_doc_leaves_out_entries_it_cannot_read(caplog):
    caplog.set_level(logging.WARNING)
    doc = {"entries": [REK_ENTRY, {**REK_ENTRY, "price_usd": "cheap"}, "REK:long_weekend"]}
    ledger = AlertLedger.from_doc(doc)
    assert ledger.to_doc() == {"entries": [REK_ENTRY]}
    assert "left out 2 entries" in caplog.text
    caplog.clear()
    assert len(AlertLedger.from_doc({"entries": [{**REK_ENTRY, "trip": ""}]})) == 0
    assert "left out 1 entry " in caplog.text


def test_from_doc_without_entries(caplog):
    caplog.set_level(logging.WARNING)
    assert len(AlertLedger.from_doc(None)) == 0
    assert len(AlertLedger.from_doc({})) == 0
    assert caplog.text == ""
    assert len(AlertLedger.from_doc({"entries": {"trip": REK}})) == 0
    assert "entries is not a list" in caplog.text


def test_record_keeps_the_entries_sorted_by_time_trip_and_dates():
    ledger = AlertLedger([entry(REK, hours_ago=1, depart="2027-06-10", ret="2027-06-13")])
    ledger.record([entry(REK, hours_ago=1), entry(LIM, hours_ago=1), entry(REK, hours_ago=5)])
    assert len(ledger) == 4
    one_hour_ago, five_hours_ago = iso_utc(NOW - timedelta(hours=1)), iso_utc(NOW - timedelta(hours=5))
    assert [(e["sent_at"], e["trip"], e["depart_date"]) for e in ledger.to_doc()["entries"]] == [
        (five_hours_ago, REK, JUNE_3),
        (one_hour_ago, LIM, JUNE_3),
        (one_hour_ago, REK, JUNE_3),
        (one_hour_ago, REK, "2027-06-10"),
    ]


def test_prune_drops_the_entries_older_than_the_retention():
    kept = entry(hours_ago=30 * 24 - 1)
    ledger = AlertLedger([entry(hours_ago=30 * 24), kept, entry(hours_ago=45 * 24)])
    assert ledger.prune(NOW, 30) == 2
    assert ledger.to_doc() == {"entries": [kept.to_dict()]}
    assert ledger.prune(NOW, 30) == 0


# ---- the file ---------------------------------------------------------------------------------------------------


def test_save_and_load_round_trip_with_one_entry_per_line(tmp_path):
    path = tmp_path / "alerts_sent.json"
    ledger = AlertLedger([entry(LIM, hours_ago=3, depart="2027-03-04", ret="2027-03-11")])
    ledger.record(entries_for_deals([make_scored()], now=NOW, channels=["telegram"]))
    assert save_ledger(path, ledger, mode="live", now=NOW)
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert (doc["schema_version"], doc["mode"], doc["updated_at"]) == (2, "live", "2027-01-20T16:17:12Z")
    assert doc["entries"][1] == REK_ENTRY
    lines = path.read_text(encoding="utf-8").splitlines()
    assert sum(1 for line in lines if line.strip().startswith('{"channels"')) == 2
    loaded = load_ledger(path, mode="live")
    assert loaded.to_doc() == ledger.to_doc()
    assert not save_ledger(path, loaded, mode="live", now=NOW + timedelta(hours=6))
    assert json.loads(path.read_text(encoding="utf-8"))["updated_at"] == "2027-01-20T16:17:12Z"


def test_a_missing_file_is_an_empty_ledger(tmp_path):
    assert len(load_ledger(tmp_path / "alerts_sent.json", mode="live")) == 0


def test_a_ledger_of_another_mode_or_schema_is_refused(tmp_path):
    path = tmp_path / "alerts_sent.json"
    save_ledger(path, AlertLedger([entry()]), mode="mock", now=NOW)
    with pytest.raises(StateModeError):
        load_ledger(path, mode="live")
    assert len(load_ledger(path, mode="mock")) == 1
    path.write_text(json.dumps({"schema_version": 1, "mode": "live", "entries": []}), encoding="utf-8")
    with pytest.raises(StateFileError):
        load_ledger(path, mode="live")


# ---- the engine writes entries only after a sent channel, and never in a dry run (§8) ---------------------------


def ledger_doc(data_dir: Path) -> dict | None:
    path = state_paths(data_dir).alerts_ledger
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def test_the_engine_records_a_deal_only_when_a_channel_sent_it(tmp_path):
    small_scenario(tmp_path / "failed", notifier=FakeNotifier({"telegram": "error", "email": "not_configured"}))
    assert ledger_doc(tmp_path / "failed") is None
    small_scenario(tmp_path / "sent", notifier=FakeNotifier({"telegram": "sent", "email": "error"}))
    assert ledger_doc(tmp_path / "sent")["entries"] == [REK_ENTRY]


def test_the_engine_drops_the_entries_past_the_retention_when_it_adds_one(tmp_path):
    kept = entry(LIM, hours_ago=29 * 24)
    old = AlertLedger([entry(LIM, hours_ago=30 * 24), kept])
    save_ledger(state_paths(tmp_path).alerts_ledger, old, mode="live", now=NOW - timedelta(days=29))
    small_scenario(tmp_path)
    assert ledger_doc(tmp_path)["entries"] == [kept.to_dict(), REK_ENTRY]


def test_a_dry_run_writes_no_entry(tmp_path):
    small_scenario(tmp_path, notifier=FakeNotifier({"telegram": "error", "email": "error"}))
    notifier = FakeNotifier()
    rek = make_trip(REK, ctx=make_ctx(NOW.date()))
    result = process_run(
        make_settings(),
        Secrets(),
        small_catalog(),
        make_ingest(make_store((rek, RUN_AT, [make_offer(338, JUNE_3, JUNE_6)])), {REK}),
        data_dir=tmp_path,
        now=NOW,
        telemetry=None,
        send_alerts=False,
        persist=False,
        notifier=notifier,
    )
    assert [trip.key for trip in result.deals] == [REK]
    assert notifier.calls == [] and result.alerts_sent == 0
    assert ledger_doc(tmp_path) is None
