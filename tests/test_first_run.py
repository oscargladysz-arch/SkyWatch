"""The first live run on an empty state and the four after it, against the fake source (ARCHITECTURE.md §2, §5.4 to
§5.7, §6.2, §7.1): what each run asks for and stores, and what the telemetry and the pages say about it.

The real catalog, the settings of the tests and simulated time. Which trips were asked for is read from the requests
and which searches failed from the answers, so nothing here relies on the program's own account of a run.
"""

from __future__ import annotations

import json
from itertools import groupby
from pathlib import Path
from typing import Any

import httpx
import pytest

from skywatch.catalog import load_catalog
from skywatch.demo.mock_api import VirtualClock, mock_transport
from skywatch.paths import state_paths, web_paths
from skywatch.run import EXIT_OK, cli
from skywatch.timeutil import parse_iso
from skywatch.trips import trip_universe
from tests.fixtures.core import make_ctx, make_settings

HOSTED = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}  # opens the live guard
STARTS = (
    "2026-12-22T07:17:42Z",
    "2026-12-22T13:17:20Z",
    "2026-12-22T19:17:05Z",
    "2026-12-23T01:17:31Z",
    "2026-12-23T07:17:11Z",
)
SLOTS = (
    "long_weekend",
    "break_8@spring-2027",
    "break_11@spring-2027",
    "break_8@postgrad-2027",
    "break_11@postgrad-2027",
)
CATALOG = load_catalog()
CITIES = {",".join(city.airports): city.code for city in CATALOG.cities()}


def coverage_order() -> list[str]:
    """Every trip there is, slot by slot and in each slot in the order of the nations."""
    trips = {trip.key for trip in trip_universe(CATALOG, make_ctx(parse_iso(STARTS[0]).date()))}
    ordered = [key for slot in SLOTS for city in CITIES.values() if (key := f"{city}:{slot}") in trips]
    assert len(ordered) == len(trips) == 363
    return ordered


ORDER = coverage_order()


def trip_of(message: dict[str, Any]) -> str:
    """The trip a search is for, read from its arguments: only long weekends name weekdays, only the trips of 11 days
    or more may take 24 hours each way, and only the spring break lies in March."""
    asked = message["params"]["arguments"]
    city = CITIES[asked["flyTo"]]
    if "fly_days" in asked:
        return f"{city}:long_weekend"
    trip_type = "break_11" if asked["max_fly_duration"] == 24 else "break_8"
    return f"{city}:{trip_type}@{'spring' if asked['departureDate'][3:] == '03/2027' else 'postgrad'}-2027"


class Run:
    """One live run, the messages the source got from it, and the files after it."""

    def __init__(self, root: Path, start: str) -> None:
        clock = VirtualClock()
        source = mock_transport(CATALOG, make_settings(), now=parse_iso(start), clock=clock)
        self.start = start
        self.messages: list[dict[str, Any]] = []
        self.unanswered: list[str] = []  # the trip of every search without a usable answer

        def answer(request: httpx.Request) -> httpx.Response:
            message = json.loads(request.content)
            response = source.handler(request)
            assert isinstance(response, httpx.Response)
            self.messages.append(message)
            if message["method"] == "tools/call" and (response.status_code != 200 or '"isError":true' in response.text):
                self.unanswered.append(trip_of(message))
            return response

        argv = ["--data-dir", str(root / "data"), "--web-data-dir", str(root / "web"), "--now", start]
        transport = httpx.MockTransport(answer)
        self.outcome = cli(argv, env=HOSTED, transport=transport, sleep=clock.sleep, clock=clock)
        state = state_paths(root / "data")
        self.offers = json.loads(state.offers.read_bytes())["trips"]
        baselines = json.loads(state.baselines.read_bytes())["trips"]
        self.samples = {key: trip["series"] for key, trip in baselines.items()}
        self.telemetry = json.loads(state.telemetry.read_bytes())
        self.summary = json.loads(web_paths(root / "web").summary.read_bytes())
        nations = [json.loads(path.read_bytes()) for path in web_paths(root / "web").nations_dir.iterdir()]
        self.pages = {trip["key"]: trip for nation in nations for city in nation["cities"] for trip in city["trips"]}

    @property
    def searches(self) -> list[dict[str, Any]]:
        return [message for message in self.messages if message["method"] == "tools/call"]

    @property
    def asked(self) -> list[str]:
        """The trips in the order in which they were asked for; one that was asked for twice stands here twice."""
        return [key for key, _ in groupby(self.searches, key=trip_of)]

    @property
    def recorded(self) -> list[str]:
        """The trips this run got through with, answered or not, in the order in which it asked for them."""
        return [key for key in self.asked if self.offers.get(key, {}).get("tried") == self.start]


def cheapest(offers: list[dict[str, Any]]) -> int:
    return min(offer["usd"] for offer in offers)


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> list[Run]:
    root = tmp_path_factory.mktemp("live")
    return [Run(root, start) for start in STARTS]


# ---- the first run -----------------------------------------------------------------------------------------


def test_every_run_opens_one_session_and_then_only_searches(runs: list[Run]) -> None:
    for run in runs:
        methods = [message["method"] for message in run.messages]
        assert methods[:2] == ["initialize", "notifications/initialized"]
        assert set(methods[2:]) == {"tools/call"}
        assert run.outcome.exit_code == EXIT_OK


def test_the_first_run_asks_in_coverage_order_until_the_next_trip_no_longer_fits(runs: list[Run]) -> None:
    first = runs[0]

    assert first.asked == ORDER[: len(first.asked)]
    assert first.telemetry["current"]["lookups"]["stop_reason"] == "request_budget"
    # 250 searches are allowed, and after the long weekends a trip needs at most two to begin with.
    assert 249 <= len(first.searches) <= 250


def test_every_trip_asked_for_gets_a_record_but_for_one_the_budget_cuts_off(runs: list[Run]) -> None:
    for run in runs:
        assert run.asked[: len(run.recorded)] == run.recorded
        assert len(run.asked) - len(run.recorded) <= 1

    first = runs[0]
    assert sorted(first.offers) == sorted(first.recorded)
    assert first.unanswered  # the fake source fails one search in fifty
    for key, record in first.offers.items():
        failed = key in first.unanswered
        assert (record["tried"], record["checked"]) == (first.start, None if failed else first.start), key
        assert not (failed and record["offers"]), key


def test_every_price_of_the_first_run_is_the_first_sample_of_its_trip(runs: list[Run]) -> None:
    first = runs[0]
    priced = {key: record["offers"] for key, record in first.offers.items() if record["offers"]}

    assert 0 < len(priced) < len(first.offers)
    assert first.samples == {key: {"2026-12-22": cheapest(offers)} for key, offers in priced.items()}


def test_the_telemetry_of_the_first_run_counts_what_the_source_saw(runs: list[Run]) -> None:
    first = runs[0]
    current = first.telemetry["current"]
    lookups = current["lookups"]
    answered = [record for record in first.offers.values() if record["checked"]]

    assert current["requests"]["total"] == len(first.messages)
    assert lookups["attempted"] == len(first.searches) == len(first.messages) - 2
    assert lookups["invalid"] + lookups["errors"] == len(first.unanswered)
    assert lookups["found"] + lookups["empty"] == len(first.searches) - len(first.unanswered)
    assert lookups["trips_checked"] == len(answered)
    assert lookups["trips_priced"] == sum(bool(record["offers"]) for record in answered) == len(first.samples)
    assert current["stages"]["lookups"] == {
        "requests": len(first.messages),
        "trips_checked": len(answered),
        "trips_priced": len(first.samples),
    }


# ---- the runs after it ---------------------------------------------------------------------------------------


def test_the_second_and_third_run_go_on_with_the_trips_that_were_never_checked(runs: list[Run]) -> None:
    for before, now in zip(runs[:2], runs[1:3]):
        # A trip that the budget cut off in the run before has no record, so it comes first.
        left = [key for key in ORDER if key not in before.offers]
        assert now.asked == left[: len(now.asked)]
        # Nothing that was stored changed.
        assert {key: now.offers[key] for key in before.offers} == before.offers
        assert {key: now.samples[key] for key in before.samples} == before.samples
        assert len(now.offers) == len(before.offers) + len(now.recorded)


def test_the_fourth_run_ends_the_round_and_begins_again(runs: list[Run]) -> None:
    first, third, fourth = runs[0], runs[2], runs[3]

    left = [key for key in ORDER if key not in third.offers]
    again = fourth.asked[len(left) :]
    assert left and fourth.asked[: len(left)] == left
    assert again and again == first.recorded[: len(again)]
    assert sorted(fourth.offers) == sorted(ORDER)


def test_the_fifth_run_asks_for_the_oldest_attempts_first_failed_ones_included(runs: list[Run]) -> None:
    first, second, _, fourth, fifth = runs

    waiting = [key for key in first.recorded if key not in fourth.recorded]
    assert waiting == first.recorded[-len(waiting) :]
    assert fifth.asked == [*waiting, *second.recorded][: len(fifth.asked)]
    # A trip whose search failed kept its place among the others, and now it has an answer.
    late = [key for key in fifth.recorded if key in {*first.unanswered, *second.unanswered} - {*fifth.unanswered}]
    assert late
    for key in late:
        assert fourth.offers[key]["tried"] in (first.start, second.start) and fourth.offers[key]["checked"] is None
        assert (fifth.offers[key]["tried"], fifth.offers[key]["checked"]) == (fifth.start, fifth.start)


def test_a_day_gives_one_sample_and_the_next_day_adds_another(runs: list[Run]) -> None:
    third, fourth = runs[2:4]
    assert {day for series in third.samples.values() for day in series} == {"2026-12-22"}

    # A trip whose search failed keeps its offers from the day before and gets no sample.
    priced = {key for key in fourth.recorded if fourth.offers[key]["checked"] == fourth.start and fourth.offers[key]["offers"]}
    assert priced
    for key, series in fourth.samples.items():
        added = {"2026-12-23": cheapest(fourth.offers[key]["offers"])} if key in priced else {}
        assert series == {**third.samples.get(key, {}), **added}, key
    assert any(len(series) == 2 for series in fourth.samples.values())


def test_the_telemetry_adds_up_over_the_runs(runs: list[Run]) -> None:
    never_checked = [run.telemetry["freshness"]["never_checked"] for run in runs]
    assert never_checked == [363 - len(run.offers) for run in runs]
    assert never_checked[0] > never_checked[1] > never_checked[2] > never_checked[3] == never_checked[4] == 0

    last = runs[-1].telemetry
    assert [run["run_id"] for run in last["runs"]] == list(STARTS)
    assert last["runs"][:4] == runs[3].telemetry["runs"]
    assert last["providers"]["kiwi"]["last_ok_at"] == last["generated_at"] > STARTS[-1]
    assert last["schedule"]["last_counting_run_at"] == STARTS[-1]
    assert last["schedule"]["due_from"] == "2026-12-23T12:47:11Z"


def test_the_pages_show_the_cheapest_stored_offer_of_every_trip(runs: list[Run]) -> None:
    for run in runs:
        stored = {key: record["offers"] for key, record in run.offers.items()}
        fares = {key: trip["fare"] and trip["fare"]["price_usd"] for key, trip in run.pages.items()}
        assert fares == {key: cheapest(stored[key]) if stored.get(key) else None for key in ORDER}
        assert run.summary["generated_at"] == run.start
        for key, trip in run.pages.items():
            assert (trip["no_data_reason"] == "not_checked") == (key not in stored), key
            assert trip["status"] == ("WARMING_UP" if stored.get(key) else "NO_DATA"), key
            assert trip["sample_days"] == len([day for day in run.samples.get(key, {}) if day < run.start[:10]]), key
