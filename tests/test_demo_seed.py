"""The replayed demo history of `--seed-demo` (ARCHITECTURE.md §9, §11, §13, §14).

`seed_demo` runs the real pipeline in demo mode against the fake source, so the tests read what it leaves behind: the
state files and the bundles. The replay with its own defaults, the one of `make seed`, takes about half a minute. It
happens once and most tests share it. The other replays are a few runs long, most of them on the small catalog.
"""

from __future__ import annotations

import functools
import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import httpx
import pytest
from jsonschema import Draft202012Validator

import skywatch.demo.seed as seed_module
from skywatch.catalog import Catalog, load_catalog
from skywatch.demo.mock_api import mock_transport
from skywatch.demo.seed import seed_demo
from skywatch.history.statefile import StateModeError
from skywatch.paths import DATA_DIR, DEMO_DATA_DIR, SCHEMAS_DIR, state_paths
from skywatch.timeutil import iso_utc
from tests.fixtures.core import NOW, make_settings, small_catalog

pytestmark = pytest.mark.slow

DEAL_TIERS = ("GOOD_DEAL", "GREAT_DEAL", "STEAL")


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def digests(root: Path, *, skip: Path | None = None) -> dict[str, str]:
    """The sha256 of every file under `root` but not under `skip`, by relative path."""
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file() and (skip is None or not path.is_relative_to(skip))
    }


@dataclass(frozen=True)
class Call:
    """One replayed run, by the arguments it gives the fake source."""

    now: datetime
    seed: int
    profile: str


@dataclass(frozen=True)
class Replay:
    """One call of `seed_demo`: what it returned, the runs it made and the directories it wrote."""

    result: dict[str, Any]
    calls: list[Call]
    state: Path
    web: Path

    @functools.cached_property
    def summary(self) -> dict[str, Any]:
        doc: dict[str, Any] = read(self.web / "summary.json")
        return doc

    @functools.cached_property
    def telemetry(self) -> dict[str, Any]:
        doc: dict[str, Any] = read(self.web / "telemetry.json")
        return doc

    @functools.cached_property
    def nations(self) -> list[dict[str, Any]]:
        return [read(path) for path in sorted((self.web / "nations").iterdir())]

    @functools.cached_property
    def trips(self) -> list[dict[str, Any]]:
        return [trip for nation in self.nations for city in nation["cities"] for trip in city["trips"]]


def replay(root: Path, *, now: datetime = NOW, catalog: Catalog | None = None, **options: Any) -> Replay:
    """`seed_demo` into root/state and root/web, on the small catalog unless another one is given."""
    calls: list[Call] = []

    def recording(*args: Any, **kwargs: Any) -> httpx.MockTransport:
        calls.append(Call(kwargs["now"], kwargs["seed"], kwargs["profile"]))
        return mock_transport(*args, **kwargs)

    state, web = root / "state", root / "web"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(seed_module, "mock_transport", recording)
        result = seed_demo(
            make_settings(), catalog or small_catalog(), now=now, data_dir=state, web_out=web, **options
        )
    return Replay(result, calls, state, web)


@pytest.fixture(scope="session")
def default(tmp_path_factory: pytest.TempPathFactory) -> Replay:
    """The replay of `make seed`: every city, with the days, the runs a day and the seed of `seed_demo` itself."""
    return replay(tmp_path_factory.mktemp("default"), catalog=load_catalog())


@pytest.fixture(scope="session")
def first_run(tmp_path_factory: pytest.TempPathFactory) -> Replay:
    """A history of one run, on every city."""
    return replay(tmp_path_factory.mktemp("first_run"), catalog=load_catalog(), days=1, runs_per_day=1)


# ---- the runs --------------------------------------------------------------------------------------------
def test_the_defaults_replay_three_runs_a_day_for_45_days_up_to_now(default: Replay) -> None:
    starts = [call.now for call in default.calls]
    assert default.result["runs"] == len(starts) == 135
    assert Counter(start.hour for start in starts) == {7: 45, 16: 45, 23: 45}
    # Two runs are 7 to 9 hours apart by the schedule, and each starts up to 12 minutes after minute 17.
    gaps = [later - earlier for earlier, later in pairwise(starts)]
    assert timedelta(hours=6, minutes=48) < min(gaps) and max(gaps) < timedelta(hours=9, minutes=12)
    assert timedelta(0) <= NOW - starts[-1] < timedelta(hours=9, minutes=12)
    delays = [start - start.replace(minute=17, second=0) for start in starts]
    assert timedelta(0) <= min(delays) and max(delays) < timedelta(minutes=12)
    assert len(set(delays)) > 100


@pytest.mark.parametrize("runs_per_day", [1, 2, 4, 6])
def test_every_day_has_its_runs_at_the_same_hours(tmp_path: Path, runs_per_day: int) -> None:
    made = replay(tmp_path, days=3, runs_per_day=runs_per_day)
    hours = Counter(call.now.hour for call in made.calls)
    assert (len(hours), set(hours.values())) == (runs_per_day, {3})
    assert made.result["runs"] == 3 * runs_per_day


def test_a_run_may_start_at_now_but_not_after_it(tmp_path: Path) -> None:
    starts = [call.now for call in replay(tmp_path / "a", days=1).calls]
    at_now = replay(tmp_path / "b", days=1, now=starts[-1])
    assert [call.now for call in at_now.calls] == starts
    second_before = replay(tmp_path / "c", days=1, now=starts[-1] - timedelta(seconds=1))
    assert [call.now for call in second_before.calls][1:] == starts[:-1]


def test_one_run_in_thirty_is_blocked_and_the_newest_is_not(default: Replay) -> None:
    profiles = [call.profile for call in default.calls]
    blocked = [i for i, profile in enumerate(profiles) if profile == "closed"]
    assert set(profiles) == {"mixed", "closed"}
    assert len(blocked) == 4 and {later - earlier for earlier, later in pairwise(blocked)} == {30}
    assert profiles[-1] == "mixed"


def test_the_telemetry_shows_the_newest_60_runs_with_the_blocked_ones(default: Replay) -> None:
    kept, runs = default.calls[-60:], default.telemetry["runs"]
    assert [run["started_at"] for run in runs] == [iso_utc(call.now) for call in kept]
    for run, call in zip(runs, kept, strict=True):
        lookups = run["lookups"]
        shown = (run["status"], run["by_provider"]["kiwi"]["status"], lookups["stop_reason"] == "http_block")
        if call.profile == "closed":
            assert shown == ("DEGRADED", "blocked", True), run["run_id"]
            assert (run["requests"]["total"], lookups["attempted"]) == (1, 0), run["run_id"]
        else:
            assert shown == ("HEALTHY", "ok", False), run["run_id"]
            assert lookups["found"] > 0, run["run_id"]
        assert abs(run["duration_s"] - lookups["loop_seconds"]) <= 1, run["run_id"]  # the searches are the run
    assert any(call.profile == "closed" for call in kept)


def test_the_bundles_show_the_newest_run(default: Replay) -> None:
    newest = iso_utc(default.calls[-1].now)
    assert default.summary["generated_at"] == default.telemetry["current"]["started_at"] == newest
    assert (default.web / "telemetry.json").read_bytes() == (default.state / "telemetry.json").read_bytes()


# ---- what the demo shows ---------------------------------------------------------------------------------
def test_the_demo_has_deals_of_several_tiers(default: Replay) -> None:
    tiers = Counter(trip["scores"]["tier"] for trip in default.trips)
    assert sum(1 for tier in DEAL_TIERS if tiers[tier]) >= 2, tiers
    assert tiers["TYPICAL"] > 0
    assert default.summary["stats"]["best_deal"]["scores"]["tier"] in DEAL_TIERS
    # An alert candidate needs a price of this run that is at least 20% below the baseline.
    assert any(run["deals_found"] > 0 for run in default.telemetry["runs"])
    assert {run["alerts_sent"] for run in default.telemetry["runs"]} == {0}


def test_the_demo_has_trips_of_every_status(default: Replay, first_run: Replay) -> None:
    assert {trip["status"] for trip in default.trips} >= {"VERIFIED", "NO_DATA"}
    assert {trip["status"] for trip in first_run.trips} == {"WARMING_UP", "NO_DATA"}
    # One run has no time for every trip.
    assert {trip["no_data_reason"] for trip in first_run.trips} >= {None, "no_itinerary", "not_checked"}
    for trip in (*default.trips, *first_run.trips):
        if trip["fare"] is not None:
            enough = trip["sample_days"] >= trip["required_days"]
            assert trip["status"] == ("VERIFIED" if enough else "WARMING_UP"), trip["key"]


def test_every_kind_of_trip_has_prices(default: Replay) -> None:
    priced = Counter(trip["trip"] for trip in default.trips if trip["fare"] is not None)
    assert set(priced) == {"long_weekend", "break_8", "break_11"}


def test_cities_that_need_a_self_transfer_have_prices_and_havana_has_none(default: Replay) -> None:
    assert any(trip["fare"] is not None for trip in default.trips if trip["self_transfer"])
    reasons = {trip["no_data_reason"] for trip in default.trips if trip["key"].startswith("HAV:")}
    assert reasons == {"no_itinerary"}


def test_a_demo_fare_has_no_booking_link_and_returns_to_the_area_it_left(default: Replay) -> None:
    areas = [{"EWR", "JFK"}, {"PHL"}, {"IAD", "BWI", "DCA"}]
    fares = {trip["key"]: trip["fare"] for trip in default.trips if trip["fare"] is not None}
    assert {fare["booking_link"] for fare in fares.values()} == {None}
    assert {option["booking_link"] for trip in default.trips for option in trip["alternatives"]} == {None}
    assert {fare["source"] for fare in fares.values()} == {"demo"}
    used = set()
    for key, fare in fares.items():
        (area,) = [i for i, airports in enumerate(areas) if fare["outbound"]["from"] in airports]
        assert fare["inbound"]["to"] in areas[area], key
        used.add(area)
    assert used == {0, 1, 2}


def test_the_dates_the_origin_and_the_stops_of_a_trip_are_those_of_its_flights(default: Replay) -> None:
    arcs = {arc["key"]: arc for arc in default.summary["globe"]["arcs"]}
    fares = {trip["key"]: trip["fare"] for trip in default.trips if trip["fare"] is not None}
    assert arcs.keys() == fares.keys()
    differ = Counter[str]()
    for key, fare in fares.items():
        out, back = fare["outbound"], fare["inbound"]
        leaves, returns = date.fromisoformat(out["departs"][:10]), date.fromisoformat(back["arrives"][:10])
        expected = {
            "price_usd": fare["price_usd"],
            "depart_date": leaves.isoformat(),
            "return_date": returns.isoformat(),
            "days": (returns - leaves).days + 1,
        }
        assert {name: fare[name] for name in expected} == expected, key
        expected |= {"origin": out["from"], "stops": max(len(out["stops"]), len(back["stops"]))}
        assert {name: arcs[key][name] for name in expected} == expected, key
        differ["stops"] += len(out["stops"]) != len(back["stops"])
        differ["home airport"] += out["from"] != back["to"]
        differ["day of the landing"] += back["departs"][:10] != back["arrives"][:10]
    assert min(differ.values()) > 0, differ  # so a member taken from the wrong direction would show


def test_the_result_counts_the_trips_of_the_bundles(default: Replay, first_run: Replay) -> None:
    for made, runs in ((default, 135), (first_run, 1)):
        statuses = Counter(trip["status"] for trip in made.trips)
        deals = sum(1 for trip in made.trips if trip["scores"]["tier"] in DEAL_TIERS)
        assert made.result == {
            "runs": runs,
            "trips_total": len(made.trips),
            "verified": statuses["VERIFIED"],
            "warming_up": statuses["WARMING_UP"],
            "no_data": statuses["NO_DATA"],
            "deals": deals,
            "export": {"files_written": 121, "files_unchanged": 0, "files_removed": 0},  # 119 nations and two more
        }
        stats = made.summary["stats"]
        assert (stats["trips_total"], stats["trips_verified"], stats["trips_warming"], stats["deals_count"]) == (
            len(made.trips), statuses["VERIFIED"], statuses["WARMING_UP"], deals,
        )


def test_mode_demo_everywhere(default: Replay) -> None:
    paths = state_paths(default.state)
    assert not paths.alerts_ledger.exists()  # no alert was sent
    assert {read(path)["mode"] for path in (paths.offers, paths.baselines, paths.telemetry)} == {"demo"}
    assert default.summary["mode"] == default.telemetry["mode"] == "demo"
    assert {run["mode"] for run in default.telemetry["runs"]} == {"demo"}
    assert (len(default.nations), {nation["mode"] for nation in default.nations}) == (119, {"demo"})


def test_every_bundle_is_valid_and_below_its_size_limit(default: Replay, first_run: Replay) -> None:
    limits = {"summary": 1536, "nation": 80, "telemetry": 250}  # KB, §9.8
    for name, limit in limits.items():
        check = Draft202012Validator(read(SCHEMAS_DIR / f"{name}.schema.json"))
        for made in (default, first_run):
            paths = sorted((made.web / "nations").iterdir()) if name == "nation" else [made.web / f"{name}.json"]
            for path in paths:
                error = next(check.iter_errors(read(path)), None)
                assert error is None, f"{path}: {error.json_path if error else ''}: {error and error.message}"
                assert path.stat().st_size < limit * 1024, path


# ---- equal replays, the wipe and the guards --------------------------------------------------------------
def test_equal_replays_give_equal_bytes_and_another_seed_does_not(tmp_path: Path) -> None:
    first, again, other = (
        replay(tmp_path / name, days=4, **options)
        for name, options in (("first", {}), ("again", {}), ("other", {"seed": 2}))
    )
    assert again.result == first.result
    assert digests(again.state) == digests(first.state)
    assert digests(again.web) == digests(first.web)
    assert len({call.seed for call in first.calls}) == 1 and {call.seed for call in other.calls} == {2}
    prices = [{trip["key"]: (trip["fare"] or {}).get("price_usd") for trip in made.trips} for made in (first, other)]
    assert prices[0].keys() == prices[1].keys() and prices[0] != prices[1]


def test_a_replay_begins_without_the_history_that_was_there(tmp_path: Path) -> None:
    clean = replay(tmp_path / "clean", days=2)
    used = tmp_path / "used"
    replay(used, days=5, seed=2)
    paths = state_paths(used / "state")
    paths.alerts_ledger.write_text('{"mode": "mock"}', encoding="utf-8")  # another mode is no obstacle
    notes = used / "state" / "notes.txt"
    notes.write_text("not a state file\n", encoding="utf-8")

    again = replay(used, days=2)

    assert again.result["runs"] == 6
    assert notes.read_text(encoding="utf-8") == "not a state file\n"
    assert digests(again.state, skip=notes) == digests(clean.state)
    assert digests(again.web) == digests(clean.web)


@pytest.mark.parametrize("data_dir", [DATA_DIR, DATA_DIR / "state"], ids=["data", "data-state"])
def test_the_live_state_is_refused_before_any_file_is_touched(
    data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_paths(*_args: Any) -> None:
        raise AssertionError("the state files were looked up before the guard")

    monkeypatch.setattr(seed_module, "state_paths", no_paths)  # without the guard the wipe would hit live files
    before = digests(DATA_DIR, skip=DEMO_DATA_DIR)
    with pytest.raises(StateModeError):
        seed_demo(make_settings(), small_catalog(), now=NOW, data_dir=data_dir, web_out=tmp_path / "web", days=1)
    assert digests(DATA_DIR, skip=DEMO_DATA_DIR) == before
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("options", [{"days": 0}, {"runs_per_day": 0}, {"runs_per_day": 7}], ids=str)
def test_a_replay_without_runs_or_with_too_many_is_refused_before_any_file_is_touched(
    tmp_path: Path, options: dict[str, int]
) -> None:
    telemetry = state_paths(tmp_path / "state").telemetry
    telemetry.parent.mkdir(parents=True)
    telemetry.write_text("{}\n", encoding="utf-8")
    with pytest.raises(ValueError, match=next(iter(options))):
        replay(tmp_path, **options)
    assert digests(tmp_path) == {"state/telemetry.json": hashlib.sha256(b"{}\n").hexdigest()}
