"""Daily-lowest baselines (ARCHITECTURE.md §6.2, §7.1, §7.3): observations, prior-only stats, warmup, trim, I/O."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from skywatch.engine import score_routes
from skywatch.history.baselines import BaselineStore, load_baselines, save_baselines
from skywatch.history.snapshots import SnapshotMerge
from skywatch.history.statefile import StateModeError, check_data_dir, save_state_doc
from skywatch.paths import DATA_DIR, DEMO_DATA_DIR
from tests.fixtures.engine.factory import NOW, make_fare, make_settings, small_catalog

TODAY = NOW.date().isoformat()  # 2026-11-29


def day(offset: int) -> str:
    return (NOW.date() + timedelta(days=offset)).isoformat()


def test_observe_keeps_the_daily_lowest():
    store = BaselineStore()
    assert store.observe("JFK-BCN", "strict", TODAY, 500) is True
    assert store.observe("JFK-BCN", "strict", TODAY, 480) is True
    assert store.observe("JFK-BCN", "strict", TODAY, 520) is False
    assert store.observe("JFK-BCN", "strict", TODAY, 480) is False
    assert store.series("JFK-BCN", "strict") == {TODAY: 480}


def test_strict_and_flex_series_are_separate():
    store = BaselineStore()
    store.observe("JFK-BCN", "strict", TODAY, 500)
    store.observe("JFK-BCN", "flex", TODAY, 300)
    assert store.series("JFK-BCN", "strict") == {TODAY: 500}
    assert store.series("JFK-BCN", "flex") == {TODAY: 300}
    with pytest.raises(ValueError):
        store.observe("JFK-BCN", "weekend", TODAY, 1)


def test_stats_use_prior_days_only():
    store = BaselineStore()
    store.observe("JFK-BCN", "strict", day(-2), 500)
    store.observe("JFK-BCN", "strict", day(-1), 520)
    store.observe("JFK-BCN", "strict", TODAY, 100)  # today's fare never influences today's baseline
    stats = store.stats("JFK-BCN", "strict", TODAY)
    assert stats == {"median": 510.0, "p25": 505.0, "min": 500, "max": 520, "sample_days": 2}
    assert store.sample_days("JFK-BCN", "strict", TODAY) == 2
    # Tomorrow, today's observation becomes a prior day.
    assert store.sample_days("JFK-BCN", "strict", day(1)) == 3
    assert store.stats("JFK-BCN", "strict", day(1))["min"] == 100


def test_no_prior_days_means_no_stats():
    store = BaselineStore()
    store.observe("JFK-BCN", "strict", TODAY, 500)
    assert store.stats("JFK-BCN", "strict", TODAY) is None
    assert store.sample_days("JFK-BCN", "strict", TODAY) == 0
    assert store.stats("EWR-XXX", "strict", TODAY) is None


def test_trim_keeps_last_window_days():
    store = BaselineStore(window_days=180)
    for i in range(200):
        store.observe("JFK-BCN", "strict", day(-i), 400 + i)
    removed = store.trim(TODAY)
    series = store.series("JFK-BCN", "strict")
    assert removed == 20
    assert len(series) == 180
    assert min(series) == day(-179)
    assert max(series) == TODAY


def test_trim_drops_empty_routes():
    store = BaselineStore(window_days=7)
    store.observe("JFK-OLD", "strict", day(-30), 400)
    store.observe("JFK-NEW", "strict", day(-1), 400)
    store.trim(TODAY)
    assert store.route_keys() == ["JFK-NEW"]


def _merge_with(key: str, fare) -> SnapshotMerge:
    merge = SnapshotMerge()
    merge.current[key] = {fare.window: fare}
    merge.fresh.add((key, fare.window))
    return merge


@pytest.mark.parametrize(("prior_days", "status"), [(0, "WARMING_UP"), (6, "WARMING_UP"), (7, "VERIFIED"), (30, "VERIFIED")])
def test_warmup_gate(prior_days, status):
    settings = make_settings()
    catalog = small_catalog()
    store = BaselineStore()
    for i in range(1, prior_days + 1):
        store.observe("JFK-BCN", "strict", day(-i), 600)
    fare = make_fare("JFK", "BCN", 420)
    store.observe("JFK-BCN", "strict", TODAY, fare.price_usd)
    routes = score_routes(settings, catalog, _merge_with("JFK-BCN", fare), store, today=TODAY)
    route = routes["JFK-BCN"]
    assert route.status == status
    assert route.sample_days == prior_days
    if status == "VERIFIED":
        assert route.drop_pct == 30.0 and route.tier == "STEAL" and route.deal_score == 87.5
        assert route.color == "#1EE37A"
    else:
        assert route.drop_pct is route.deal_score is route.tier is route.color is None
        assert route.provisional_value_score is not None  # Warmup Preview still scores it


def test_warmup_counts_distinct_days_not_runs():
    store = BaselineStore()
    for _ in range(4):  # four runs on the same day = one observation day
        store.observe("JFK-BCN", "strict", day(-1), 500)
    assert store.sample_days("JFK-BCN", "strict", TODAY) == 1


def test_flex_primary_fare_uses_the_flex_history():
    settings = make_settings()
    store = BaselineStore()
    for i in range(1, 8):
        store.observe("JFK-BCN", "flex", day(-i), 800)
    fare = make_fare("JFK", "BCN", 600, nights=7)
    routes = score_routes(settings, small_catalog(), _merge_with("JFK-BCN", fare), store, today=TODAY)
    assert routes["JFK-BCN"].status == "VERIFIED"
    assert routes["JFK-BCN"].baseline["median"] == 800.0
    assert routes["JFK-BCN"].drop_pct == 25.0


# --------------------------------------------------------------------------- persistence


def test_save_and_load_round_trip(tmp_path):
    path = tmp_path / "history" / "route_baselines.json"
    store = BaselineStore()
    store.observe("JFK-BCN", "strict", day(-1), 500)
    store.observe("JFK-BCN", "strict", TODAY, 450)
    store.observe("EWR-TYO", "flex", day(-3), 900)
    assert save_baselines(path, store, mode="live", now=NOW) is True

    doc = json.loads(path.read_text())
    assert doc["mode"] == "live" and doc["schema_version"] == 1 and doc["window_days"] == 180
    assert doc["updated_at"] == "2026-11-29T12:00:00Z"
    block = doc["routes"]["JFK-BCN"]["strict"]
    assert block["series"] == {day(-1): 500, TODAY: 450}
    assert block["stats"] == {"median": 500.0, "p25": 500.0, "min": 500, "max": 500, "sample_days": 1, "as_of": TODAY}
    assert "flex" not in doc["routes"]["JFK-BCN"]

    loaded = load_baselines(path, mode="live")
    assert loaded.series("JFK-BCN", "strict") == store.series("JFK-BCN", "strict")
    assert loaded.series("EWR-TYO", "flex") == {day(-3): 900}


def test_file_is_deterministic_with_one_route_per_line(tmp_path):
    path = tmp_path / "route_baselines.json"
    store = BaselineStore()
    for key in ("PHL-MAD", "JFK-BCN", "EWR-TYO"):
        store.observe(key, "strict", day(-1), 500)
    save_baselines(path, store, mode="live", now=NOW)
    lines = path.read_text().splitlines()
    route_lines = [ln for ln in lines if ln.startswith('"') and "-" in ln.split(":")[0] and "series" in ln]
    assert [ln.split(":")[0] for ln in route_lines] == ['"EWR-TYO"', '"JFK-BCN"', '"PHL-MAD"']
    assert path.read_text().endswith("\n")


def test_write_only_if_changed_keeps_updated_at(tmp_path):
    path = tmp_path / "route_baselines.json"
    store = BaselineStore()
    store.observe("JFK-BCN", "strict", day(-1), 500)
    assert save_baselines(path, store, mode="live", now=NOW) is True
    before = path.read_text()
    # A later run on the same day with nothing new: no write, updated_at untouched.
    assert save_baselines(path, store, mode="live", now=NOW + timedelta(hours=6)) is False
    assert path.read_text() == before
    store.observe("JFK-BCN", "strict", TODAY, 480)
    assert save_baselines(path, store, mode="live", now=NOW + timedelta(hours=6)) is True
    assert json.loads(path.read_text())["updated_at"] == "2026-11-29T18:00:00Z"


def test_load_ignores_malformed_entries(tmp_path):
    path = tmp_path / "route_baselines.json"
    doc = {
        "schema_version": 1,
        "mode": "live",
        "updated_at": "2026-11-29T00:00:00Z",
        "window_days": 180,
        "routes": {"JFK-BCN": {"strict": {"series": {day(-1): 500, "yesterday": 1, day(-2): -5, day(-3): "x"}}}},
    }
    path.write_text(json.dumps(doc))
    store = load_baselines(path, mode="live")
    assert store.series("JFK-BCN", "strict") == {day(-1): 500}


def test_missing_file_gives_an_empty_store(tmp_path):
    assert load_baselines(tmp_path / "nope.json", mode="live").route_keys() == []


# --------------------------------------------------------------------------- mode guards


@pytest.mark.parametrize("file_mode", ["mock", "demo", None])
def test_live_run_refuses_non_live_state(tmp_path, file_mode):
    path = tmp_path / "route_baselines.json"
    doc = {"schema_version": 1, "updated_at": "2026-11-29T00:00:00Z", "routes": {}, "window_days": 180}
    if file_mode:
        doc["mode"] = file_mode
    path.write_text(json.dumps(doc))
    with pytest.raises(StateModeError):
        load_baselines(path, mode="live")


def test_demo_run_loads_its_own_state(tmp_path):
    path = tmp_path / "route_baselines.json"
    store = BaselineStore()
    store.observe("JFK-BCN", "strict", day(-1), 500)
    save_baselines(path, store, mode="demo", now=NOW)
    assert load_baselines(path, mode="demo").series("JFK-BCN", "strict") == {day(-1): 500}
    with pytest.raises(StateModeError):
        load_baselines(path, mode="live")


def test_non_live_modes_refuse_the_live_data_dir(tmp_path):
    check_data_dir(DATA_DIR, "live")
    check_data_dir(tmp_path, "mock")
    check_data_dir(DEMO_DATA_DIR / "seed", "demo")
    for mode in ("mock", "demo"):
        with pytest.raises(StateModeError):
            check_data_dir(DATA_DIR, mode)


def test_non_live_write_into_live_dir_is_refused():
    target = DATA_DIR / "history" / "route_baselines.json"
    existed = target.exists()
    try:
        with pytest.raises(StateModeError):
            save_baselines(target, BaselineStore(), mode="mock", now=NOW)
        with pytest.raises(StateModeError):
            save_state_doc(DATA_DIR / "alerts_sent.json", {"entries": []}, mode="demo", now=NOW)
        assert target.exists() == existed
    finally:  # never leave test debris in the live dir
        if not existed and target.exists():
            target.unlink()


def test_dates_are_iso_and_sorted_in_series():
    store = BaselineStore()
    for d in (day(-1), day(-3), day(-2)):
        store.observe("JFK-BCN", "strict", d, 500)
    assert list(store.series("JFK-BCN", "strict")) == sorted([day(-1), day(-2), day(-3)])
    with pytest.raises(ValueError):
        store.observe("JFK-BCN", "strict", "2026-13-01", 500)
    assert date.fromisoformat(TODAY) == NOW.date()
