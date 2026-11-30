"""Current-fare snapshots (ARCHITECTURE.md §6.2, §7.2): fresh replaces, carry-forward TTL, expiry, I/O, guards."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from skywatch.history.snapshots import (
    best_fresh_fares,
    is_carry_forward_valid,
    load_snapshots,
    merge_snapshots,
    save_snapshots,
)
from skywatch.history.statefile import StateModeError
from tests.fixtures.engine.factory import NOW, make_fare

TTL = 72


def test_best_fresh_fares_picks_cheapest_per_route_and_window():
    fares = [
        make_fare("JFK", "BCN", 520),
        make_fare("JFK", "BCN", 480, depart="2027-01-07"),
        make_fare("JFK", "BCN", 300, nights=7),
        make_fare("EWR", "BCN", 610),
    ]
    best = best_fresh_fares(fares)
    assert best[("JFK-BCN", "strict")].price_usd == 480
    assert best[("JFK-BCN", "flex")].price_usd == 300
    assert best[("EWR-BCN", "strict")].price_usd == 610


def test_best_fresh_fares_tie_breaks_by_source_priority_then_dates():
    a = make_fare("JFK", "BCN", 500, source="travelpayouts_latest")
    b = make_fare("JFK", "BCN", 500, source="travelpayouts_dates", depart="2027-02-01")
    assert best_fresh_fares([a, b])[("JFK-BCN", "strict")] is b


def test_best_fresh_fares_filters_keys_and_windows():
    fares = [make_fare("JFK", "BCN", 500), make_fare("JFK", "XXX", 100), make_fare("JFK", "BCN", 200, nights=6)]
    best = best_fresh_fares(fares, valid_keys={"JFK-BCN"}, windows=("strict",))
    assert list(best) == [("JFK-BCN", "strict")]


def test_fresh_fare_replaces_stored_even_when_more_expensive():
    stored = {"JFK-BCN": {"strict": make_fare("JFK", "BCN", 400, observed=NOW - timedelta(hours=6))}}
    fresh = best_fresh_fares([make_fare("JFK", "BCN", 650)])
    merge = merge_snapshots(stored, fresh, now=NOW, ttl_hours=TTL)
    assert merge.fare("JFK-BCN", "strict").price_usd == 650
    assert merge.is_fresh("JFK-BCN", "strict")
    assert merge.carried == 0 and merge.expired == 0


def test_replacement_is_per_window():
    old_flex = make_fare("JFK", "BCN", 300, nights=7, observed=NOW - timedelta(hours=6))
    stored = {"JFK-BCN": {"strict": make_fare("JFK", "BCN", 400, observed=NOW - timedelta(hours=6)), "flex": old_flex}}
    merge = merge_snapshots(stored, best_fresh_fares([make_fare("JFK", "BCN", 450)]), now=NOW, ttl_hours=TTL)
    assert merge.fare("JFK-BCN", "strict").price_usd == 450 and merge.is_fresh("JFK-BCN", "strict")
    assert merge.fare("JFK-BCN", "flex") == old_flex and not merge.is_fresh("JFK-BCN", "flex")
    assert merge.carried == 1


@pytest.mark.parametrize(("age_hours", "kept"), [(6, True), (71.9, True), (72, False), (96, False)])
def test_carry_forward_ttl(age_hours, kept):
    fare = make_fare("JFK", "BCN", 400, observed=NOW - timedelta(hours=age_hours), depart="2027-01-14")
    merge = merge_snapshots({"JFK-BCN": {"strict": fare}}, {}, now=NOW, ttl_hours=TTL)
    assert (merge.fare("JFK-BCN", "strict") is not None) is kept
    assert merge.expired == (0 if kept else 1)
    assert not merge.is_fresh("JFK-BCN", "strict")


@pytest.mark.parametrize(("depart", "kept"), [("2026-11-28", False), ("2026-11-29", True), ("2026-11-30", True)])
def test_carry_forward_requires_departure_today_or_later(depart, kept):
    fare = make_fare("JFK", "BCN", 400, observed=NOW - timedelta(hours=6), depart=depart)
    assert is_carry_forward_valid(fare, now=NOW, ttl_hours=TTL) is kept


def test_unparseable_observed_at_is_dropped():
    fare = make_fare("JFK", "BCN", 400)
    broken = type(fare)(**{**fare.to_dict(), "observed_at": "not-a-time"})
    assert is_carry_forward_valid(broken, now=NOW, ttl_hours=TTL) is False


def test_primary_is_strict_else_flex():
    flex = make_fare("JFK", "BCN", 300, nights=7)
    strict = make_fare("JFK", "BCN", 900)
    merge = merge_snapshots({}, best_fresh_fares([flex, strict]), now=NOW, ttl_hours=TTL)
    assert merge.primary("JFK-BCN") == strict  # strict wins even though flex is cheaper
    merge = merge_snapshots({}, best_fresh_fares([flex]), now=NOW, ttl_hours=TTL)
    assert merge.primary("JFK-BCN") == flex
    assert merge.primary("EWR-BCN") is None


def test_disabled_window_drops_stored_fares():
    stored = {"JFK-BCN": {"flex": make_fare("JFK", "BCN", 300, nights=7, observed=NOW - timedelta(hours=6))}}
    merge = merge_snapshots(stored, {}, now=NOW, ttl_hours=TTL, windows=("strict",))
    assert merge.current == {}
    assert merge.expired == 1


def test_save_and_load_round_trip(tmp_path):
    path = tmp_path / "state" / "snapshots.json"
    strict = make_fare(
        "JFK", "TYO", 899, airline="JL", stops=0, duration_minutes=840, dest_airport="NRT",
        found_at="2026-11-28T10:11:12Z", aviasales_link="https://www.aviasales.com/search/x", weekday_match=True,
    )
    flex = make_fare("EWR", "BCN", 300, nights=7)
    current = {"JFK-TYO": {"strict": strict}, "EWR-BCN": {"flex": flex}, "PHL-MAD": {}}
    assert save_snapshots(path, current, mode="live", now=NOW) is True
    doc = json.loads(path.read_text())
    assert set(doc["routes"]) == {"JFK-TYO", "EWR-BCN"}  # only routes holding a fare
    assert doc["routes"]["JFK-TYO"] == {"strict": strict.to_dict(), "flex": None}
    assert doc["routes"]["EWR-BCN"]["strict"] is None
    assert load_snapshots(path, mode="live") == {"JFK-TYO": {"strict": strict}, "EWR-BCN": {"flex": flex}}
    assert save_snapshots(path, current, mode="live", now=NOW + timedelta(hours=6)) is False  # unchanged


def test_one_route_per_line(tmp_path):
    path = tmp_path / "snapshots.json"
    current = {k: {"strict": make_fare(*k.split("-"), 500)} for k in ("JFK-BCN", "EWR-MAD", "PHL-TYO")}
    save_snapshots(path, current, mode="live", now=NOW)
    route_lines = [ln for ln in path.read_text().splitlines() if ln.startswith('"') and '"strict"' in ln]
    assert len(route_lines) == 3


def test_load_skips_malformed_fares(tmp_path):
    path = tmp_path / "snapshots.json"
    good = make_fare("JFK", "BCN", 500)
    doc = {
        "schema_version": 1,
        "mode": "live",
        "updated_at": "2026-11-29T00:00:00Z",
        "routes": {
            "JFK-BCN": {"strict": good.to_dict(), "flex": {"price_usd": 1}},
            "EWR-BCN": {"strict": good.to_dict()},  # key mismatch -> skipped
        },
    }
    path.write_text(json.dumps(doc))
    assert load_snapshots(path, mode="live") == {"JFK-BCN": {"strict": good}}


def test_live_run_refuses_mock_snapshots(tmp_path):
    path = tmp_path / "snapshots.json"
    save_snapshots(path, {"JFK-BCN": {"strict": make_fare("JFK", "BCN", 500, source="mock")}}, mode="mock", now=NOW)
    with pytest.raises(StateModeError):
        load_snapshots(path, mode="live")
    assert load_snapshots(path, mode="mock")["JFK-BCN"]["strict"].source == "mock"
