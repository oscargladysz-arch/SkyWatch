"""End to end: four weeks of `--mock-api` runs on the small catalog (ARCHITECTURE.md §7.3, §8, §9, §11, §14).

Every run goes through `skywatch.run.cli`. The fake source answers in simulated time, a recording notifier takes the
place of the alert channels, and state and bundles go to a temporary directory. One run a day starts in the morning.
Two more follow the first run that sends an alert, 20 minutes apart: one like it, and one that the source blocks.
"""

from __future__ import annotations

import functools
import hashlib
import json
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

import skywatch.run as run_module
from skywatch.engine import EngineResult
from skywatch.paths import DATA_DIR, DEMO_DATA_DIR, SCHEMAS_DIR
from skywatch.run import RunOutcome, cli
from skywatch.timeutil import iso_utc
from tests.fixtures.engine.factory import FakeNotifier, small_catalog

pytestmark = pytest.mark.slow

DAYS = 28
FIRST_START = datetime(2026, 12, 8, 7, 17, 42, tzinfo=UTC)
A_DAY_LATER = timedelta(days=1, minutes=1)  # so that no two runs are exactly 72 hours apart
NATIONS = ["IS", "JP", "MC", "PE", "TV"]


def files(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def live_data() -> dict[str, str]:
    """The sha256 of every file under data/ outside data/demo/."""
    return {
        str(path): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in DATA_DIR.rglob("*")
        if path.is_file() and not path.is_relative_to(DEMO_DATA_DIR)
    }


@dataclass(frozen=True)
class Run:
    """One run and the files it left behind."""

    kind: str  # "daily", "again" or "blocked"
    start: datetime
    outcome: RunOutcome
    state: dict[str, bytes]
    web: dict[str, bytes]
    messages: int  # calls of the notifier so far

    @property
    def engine(self) -> EngineResult:
        assert self.outcome.engine is not None, (self.start, self.outcome.error)
        return self.outcome.engine

    @functools.cached_property
    def summary(self) -> dict[str, Any]:
        doc: dict[str, Any] = json.loads(self.web["summary.json"])
        return doc

    @functools.cached_property
    def telemetry(self) -> dict[str, Any]:
        doc: dict[str, Any] = json.loads(self.web["telemetry.json"])
        return doc

    @functools.cached_property
    def trips(self) -> dict[str, dict[str, Any]]:
        """The trips of the nation bundles by key."""
        nations = [json.loads(self.web[f"nations/{iso2}.json"]) for iso2 in NATIONS]
        return {trip["key"]: trip for nation in nations for city in nation["cities"] for trip in city["trips"]}


@dataclass(frozen=True)
class Simulation:
    runs: list[Run]
    notifier: FakeNotifier
    live_before: dict[str, str]
    live_after: dict[str, str]

    def around(self, kind: str) -> tuple[Run, Run, Run]:
        """The only run of a kind, between the run before it and the run after it."""
        (index,) = [i for i, run in enumerate(self.runs) if run.kind == kind]
        return self.runs[index - 1], self.runs[index], self.runs[index + 1]

    def fares(self) -> Iterator[tuple[str, dict[str, Any]]]:
        """The fare of every trip after every run, with the trip key."""
        for run in self.runs:
            for key, trip in run.trips.items():
                if trip["fare"] is not None:
                    yield key, trip["fare"]


@pytest.fixture(scope="module")
def sim(tmp_path_factory: pytest.TempPathFactory) -> Simulation:
    root = tmp_path_factory.mktemp("e2e")
    state, web = root / "state", root / "web"
    notifier = FakeNotifier()  # Telegram takes every message, email is not set up
    runs: list[Run] = []

    def run(kind: str, start: datetime, *argv: str) -> None:
        dirs = ["--data-dir", str(state), "--web-data-dir", str(web)]
        outcome = cli(["--mock-api", "--now", iso_utc(start), *dirs, *argv], env={}, notifier=notifier)
        runs.append(Run(kind, start, outcome, files(state), files(web), len(notifier.calls)))

    before = live_data()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(run_module, "load_validated_catalog", lambda _settings: small_catalog())
        for day in range(DAYS):
            start = FIRST_START + day * A_DAY_LATER
            run("daily", start)
            if len(notifier.calls) == 1 and all(done.kind == "daily" for done in runs):
                run("again", start + timedelta(minutes=20))
                run("blocked", start + timedelta(minutes=40), "--mock-profile", "closed")
    return Simulation(runs, notifier, before, live_data())


def test_every_run_ends_with_exit_code_0(sim: Simulation) -> None:
    ends = [(run.outcome.exit_code, run.outcome.mode, run.outcome.error) for run in sim.runs]
    assert ends == [(0, "mock", None)] * (DAYS + 2)


def test_a_trip_is_verified_once_three_earlier_days_gave_a_price(sim: Simulation) -> None:
    priced: defaultdict[str, set[date]] = defaultdict(set)  # trip key -> the days with a price of that day
    first_verified: dict[str, int] = {}
    for run in sim.runs:
        today = run.start.date()
        for key, trip in run.trips.items():
            earlier = len(priced[key] - {today})
            fare = trip["fare"]
            expected = "NO_DATA" if fare is None else "WARMING_UP" if earlier < 3 else "VERIFIED"
            assert (trip["status"], trip["sample_days"]) == (expected, earlier), (run.start, key)
            if fare is not None and fare["observed_at"] == iso_utc(run.start):
                priced[key].add(today)
            if expected == "VERIFIED":
                first_verified.setdefault(key, (today - FIRST_START.date()).days)
    assert len(first_verified) >= 10
    assert min(first_verified.values()) == 3


def test_a_deal_is_sent_once_and_again_only_when_72_hours_are_over_or_the_price_fell_by_5_percent(
    sim: Simulation,
) -> None:
    sent: dict[str, tuple[datetime, int]] = {}  # trip key -> when and at what price it was sent
    messages: list[list[str]] = []
    held_back = sent_again = 0
    for run in sim.runs:
        news = []
        for deal in run.engine.deals:
            key, trip = deal.key, run.trips[deal.key]
            price = trip["fare"]["price_usd"]
            assert trip["scores"]["drop_pct"] >= 20 and trip["fare"]["observed_at"] == iso_utc(run.start), key
            if key in sent and run.start - sent[key][0] < timedelta(hours=72) and 100 * price > 95 * sent[key][1]:
                held_back += 1
                continue
            sent_again += key in sent
            sent[key] = (run.start, price)
            news.append(key)
        assert [deal.key for deal in run.engine.new_deals] == news, run.start
        assert run.engine.alerts_sent == run.telemetry["current"]["alerts_sent"] == len(news), run.start
        assert run.telemetry["current"]["deals_found"] == len(run.engine.deals), run.start
        messages += [news] if news else []
        assert run.messages == len(messages), run.start
    assert sim.notifier.sent_keys == messages
    assert held_back > 0 and sent_again > 0


def test_a_second_run_within_the_hour_finds_the_same_deals_and_sends_nothing(sim: Simulation) -> None:
    alert, again, _ = sim.around("again")
    assert "alerts_sent.json" not in sim.runs[0].state
    entries = json.loads(alert.state["alerts_sent.json"])["entries"]
    assert [entry["trip"] for entry in entries] == sorted(sim.notifier.sent_keys[0])
    assert {deal.key for deal in again.engine.deals} >= set(sim.notifier.sent_keys[0])
    assert (again.messages, again.engine.new_deals) == (1, [])
    assert again.state["alerts_sent.json"] == alert.state["alerts_sent.json"]


def test_a_blocked_run_changes_no_price_and_the_next_run_is_healthy(sim: Simulation) -> None:
    before, blocked, after = sim.around("blocked")
    assert blocked.telemetry["health"] == {
        "status": "DEGRADED",
        "reasons": ["kiwi blocked the run: http_block after 1 request"],
    }
    assert blocked.outcome.export == {"files_written": 2, "files_unchanged": 5, "files_removed": 0}
    assert {name for name in blocked.web if blocked.web[name] != before.web[name]} == {"summary.json", "telemetry.json"}
    assert blocked.summary == {**before.summary, "generated_at": iso_utc(blocked.start)}
    assert blocked.trips == before.trips and any(trip["fare"] for trip in blocked.trips.values())
    assert (before.telemetry["health"]["status"], after.telemetry["health"]["status"]) == ("HEALTHY", "HEALTHY")


def test_the_telemetry_lists_every_run(sim: Simulation) -> None:
    runs = sim.runs[-1].telemetry["runs"]
    assert [run["started_at"] for run in runs] == [iso_utc(run.start) for run in sim.runs]
    assert [run["status"] for run in runs] == ["DEGRADED" if run.kind == "blocked" else "HEALTHY" for run in sim.runs]
    assert sum(run["alerts_sent"] for run in runs) == sum(len(keys) for keys in sim.notifier.sent_keys)


def test_every_bundle_is_valid_after_every_run(sim: Simulation) -> None:
    checks = {
        name: Draft202012Validator(json.loads((SCHEMAS_DIR / f"{name}.schema.json").read_text(encoding="utf-8")))
        for name in ("summary", "nation", "telemetry")
    }
    for run in sim.runs:
        assert sorted(run.web) == [*(f"nations/{iso2}.json" for iso2 in NATIONS), "summary.json", "telemetry.json"]
        for name, content in run.web.items():
            check = checks["nation" if name.startswith("nations/") else name.removesuffix(".json")]
            assert [f"{error.json_path}: {error.message}" for error in check.iter_errors(json.loads(content))] == [], (
                run.start,
                name,
            )


def test_mock_data_says_so_everywhere_and_links_to_no_booking(sim: Simulation) -> None:
    for run in sim.runs:
        assert {json.loads(content)["mode"] for content in (*run.state.values(), *run.web.values())} == {"mock"}
    assert {(fare["source"], fare["booking_link"]) for _, fare in sim.fares()} == {("mock", None)}
    options = [option for run in sim.runs for trip in run.trips.values() for option in trip["alternatives"]]
    assert {option["booking_link"] for option in options} == {None}


def test_every_fare_returns_to_the_home_area_it_left(sim: Simulation) -> None:
    areas = ({"EWR", "JFK"}, {"PHL"}, {"IAD", "BWI", "DCA"})
    used = set()
    for key, fare in sim.fares():
        (area,) = [i for i, airports in enumerate(areas) if fare["outbound"]["from"] in airports]
        assert fare["inbound"]["to"] in areas[area], key
        used.add(area)
    assert len(used) > 1


def test_the_live_data_is_untouched(sim: Simulation) -> None:
    assert sim.live_after == sim.live_before
