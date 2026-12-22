"""run_ingestion (ARCHITECTURE.md §2, §5.5, §5.7): the order of its steps, the live guard, what happens to the stored
offers, and what the recorder and the caller get. The rules of the search loop itself are in tests/test_kiwi.py.

A scripted source behind an httpx.MockTransport answers. Only its answers and the pauses move the clock. A live or dry
run gets its own `env`, because the hermetic-env fixture has removed the guard variables of the process.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, NamedTuple

import httpx
import pytest

from skywatch.config import Settings
from skywatch.history.baselines import BaselineStore, save_baselines
from skywatch.history.offers import OfferStore, load_offers, save_offers
from skywatch.history.statefile import StateFileError, StateModeError
from skywatch.ingest import pipeline
from skywatch.ingest.pipeline import run_ingestion
from skywatch.models import IngestResult, Offer, RunMode
from skywatch.paths import state_paths
from skywatch.telemetry import TelemetryRecorder, bundle_mode_for
from skywatch.trips import Trip
from tests.fixtures.core import NOW, RUN_AT, make_ctx, make_offer, make_settings, make_store, make_trip, small_catalog

URL = "https://kiwi.example.test"
GUARD_NOTE = "live searches are off outside CI (set SKYWATCH_ALLOW_LIVE=1 to override)"
DISABLED_NOTE = "kiwi is disabled in settings"
HOSTED = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}
ALLOW = {"SKYWATCH_ALLOW_LIVE": "1"}

# With break_8 alone the small catalog has six trips with one search each. This is their order when none was asked for.
OFF = {"enabled": False}
BREAK_8 = {"long_weekend": OFF, "break_11": OFF}
LIM_SPRING, REK_SPRING, NCE_SPRING, LIM_LATER, REK_LATER, NCE_LATER = TRIPS = [
    f"{city}:break_8@{part}-2027" for part in ("spring", "postgrad") for city in ("LIM", "REK", "NCE")
]


def settings_of(kiwi: Mapping[str, Any] | None = None, trips: Mapping[str, Any] = BREAK_8) -> Settings:
    return make_settings({"kiwi": {"base_url": URL, **(kiwi or {})}, "trips": trips})


LONGER = settings_of(trips={**BREAK_8, "break_8": {"max_travel_minutes": 840}})  # the same trips with other queries


# ---- the scripted source -----------------------------------------------------------------------------


class Clock:
    """Monotonic seconds that move only when the source answers or the loop sleeps."""

    def __init__(self) -> None:
        self.now = 500.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class Source(httpx.MockTransport):
    """Sells one trip that fits per search, for 400 dollars plus the number of the request.

    `replies` names the requests that get something else: a response, an exception, or None for an empty list.
    `seconds` says how long the answers take, one second where it says nothing.
    """

    def __init__(self, replies: Mapping[int, Any] | None = None, seconds: Sequence[float] = ()) -> None:
        super().__init__(self._answer)
        self.clock = Clock()
        self.replies = replies or {}
        self.seconds = seconds
        self.requests: list[httpx.Request] = []
        self.closed = 0

    def close(self) -> None:
        self.closed += 1

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        number = len(self.requests)
        self.clock.now += self.seconds[number - 1] if number <= len(self.seconds) else 1.0
        reply = self.replies.get(number, "a trip")
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, httpx.Response):
            return reply
        message = json.loads(request.content)
        if message["method"] == "notifications/initialized":
            return httpx.Response(202)
        result: dict[str, Any] = {"protocolVersion": "2025-06-18"}
        if message["method"] == "tools/call":
            itineraries = [] if reply is None else [itinerary(message["params"]["arguments"], 400 + number)]
            content = {"currency": "USD", "error": None, "itineraries": itineraries}
            result = {"isError": False, "structuredContent": content}
        return httpx.Response(200, text=f"data: {json.dumps({'id': message['id'], 'result': result})}\r\n\r\n")


def itinerary(asked: Mapping[str, Any], price: int) -> dict[str, Any]:
    """Eight days from the second day asked for: out from JFK in the morning, and home a week later."""
    out = datetime.strptime(asked["departureDate"], "%d/%m/%Y") + timedelta(days=1)

    def way(origin: str, dest: str, day: datetime) -> dict[str, Any]:
        times = {"departureTime": f"{day:%Y-%m-%d}T09:00:00", "arrivalTime": f"{day:%Y-%m-%d}T19:00:00"}
        return {"durationSeconds": 25_200, "segments": [{"from": origin, "to": dest, "carrierName": "Test", **times}]}

    city = asked["flyTo"][:3]
    ways = {"outbound": way("JFK", city, out), "inbound": way(city, "JFK", out + timedelta(days=7))}
    return {"id": "a|b", "tripType": "return", "price": price, "bookingUrl": None, **ways}


class Run(NamedTuple):
    result: IngestResult
    source: Source
    doc: dict[str, Any]  # the telemetry document

    @property
    def notes(self) -> Any:
        return self.doc["current"]["notes"]


def telemetry_of(recorder: TelemetryRecorder) -> dict[str, Any]:
    return recorder.finalize(
        finished_at=NOW + timedelta(minutes=5), deals_found=0, alerts_sent=0, coverage={}, baseline_maturity_pct=0.0
    )


def ingest(
    data_dir: Path,
    *,
    mode: RunMode = "live",
    env: Mapping[str, str] | None = ALLOW,
    settings: Settings | None = None,
    source: Source | None = None,
    now: datetime = NOW,
    persist: bool = True,
    recorder: TelemetryRecorder | None = None,
) -> Run:
    settings, source = settings or settings_of(), source or Source()
    recorder = recorder or TelemetryRecorder(settings, previous=None, started_at=now, mode=mode)
    result = run_ingestion(
        settings, small_catalog(), data_dir=data_dir, now=now, mode=mode, telemetry=recorder, transport=source,
        env=env, persist=persist, sleep=source.clock.sleep, clock=source.clock,
    )
    return Run(result, source, telemetry_of(recorder))


def trip(key: str, settings: Settings | None = None) -> Trip:
    return make_trip(key, ctx=make_ctx(NOW.date(), settings or settings_of()))


def offer(key: str, price: int = 500) -> Offer:
    """An offer that fits the trip."""
    airport = {"LIM": "LIM", "REK": "KEF", "NCE": "NCE"}[key[:3]]
    days = ("2027-03-05", "2027-03-12") if "spring" in key else ("2027-06-07", "2027-06-14")
    return make_offer(price, *days, dest=airport)


def ago(hours: float) -> str:
    return (NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def store_offers(data_dir: Path, *attempts: tuple[Trip, str, list[Offer] | None], mode: RunMode = "live") -> Path:
    path = state_paths(data_dir).offers
    save_offers(path, make_store(*attempts), mode=bundle_mode_for(mode), now=NOW - timedelta(hours=1))
    return path


def stored(data_dir: Path) -> dict[str, tuple[str, str | None, list[int]]]:
    """The trips of the saved file: when each was tried and checked, and its prices."""
    trips = json.loads(state_paths(data_dir).offers.read_text(encoding="utf-8"))["trips"]
    return {key: (raw["tried"], raw["checked"], [item["usd"] for item in raw["offers"]]) for key, raw in trips.items()}


# ---- whether a run sends -----------------------------------------------------------------------------

GUARD_CASES: dict[str, tuple[dict[str, str], bool]] = {
    "no variable": ({}, False),
    "GitHub-hosted runner": (HOSTED, True),
    "GITHUB_ACTIONS alone": ({"GITHUB_ACTIONS": "true"}, False),
    "self-hosted runner": ({**HOSTED, "RUNNER_ENVIRONMENT": "self-hosted"}, False),
    "act": ({**HOSTED, "ACT": "true"}, False),
    "act with an empty value": ({**HOSTED, "ACT": ""}, False),
    "SKYWATCH_ALLOW_LIVE": (ALLOW, True),
    "SKYWATCH_ALLOW_LIVE under act": ({**HOSTED, "ACT": "true", **ALLOW}, True),
    "GITHUB_ACTIONS True": ({**HOSTED, "GITHUB_ACTIONS": "True"}, False),
    "GITHUB_ACTIONS yes": ({**HOSTED, "GITHUB_ACTIONS": "yes"}, False),
    "RUNNER_ENVIRONMENT GitHub-hosted": ({**HOSTED, "RUNNER_ENVIRONMENT": "GitHub-hosted"}, False),
    "SKYWATCH_ALLOW_LIVE true": ({"SKYWATCH_ALLOW_LIVE": "true"}, False),
    "SKYWATCH_ALLOW_LIVE yes": ({"SKYWATCH_ALLOW_LIVE": "yes"}, False),
    "SKYWATCH_ALLOW_LIVE 0": ({"SKYWATCH_ALLOW_LIVE": "0"}, False),
}


@pytest.mark.parametrize("mode", ["live", "dry_run"])
@pytest.mark.parametrize(("env", "sends"), GUARD_CASES.values(), ids=GUARD_CASES)
def test_only_a_github_hosted_runner_or_the_override_lets_a_live_or_dry_run_send(
    tmp_path: Path, mode: RunMode, env: dict[str, str], sends: bool
) -> None:
    store_offers(tmp_path, (trip(REK_SPRING), ago(20), [offer(REK_SPRING)]))
    run = ingest(tmp_path, mode=mode, env=env)
    result = run.result
    if sends:
        assert (result.stop_reason, result.provider_status, run.notes) == ("all_checked", "ok", [])
        assert len(run.source.requests) == 8  # two open the session
    else:
        assert (result.stop_reason, result.provider_status, run.notes) == ("disabled", "disabled", [GUARD_NOTE])
        assert (run.source.requests, result.lookups, result.checked) == ([], [], frozenset())
        assert stored(tmp_path) == {REK_SPRING: (ago(20), ago(20), [500])}
    assert run.doc["providers"]["kiwi"]["status"] == result.provider_status


def test_without_env_the_guard_reads_the_environment_of_the_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert ingest(tmp_path, env=None).source.requests == []
    for name, value in HOSTED.items():
        monkeypatch.setenv(name, value)
    assert len(ingest(tmp_path, env=None).source.requests) == 8


@pytest.mark.parametrize("mode", ["mock", "demo"])
def test_a_mock_or_demo_run_needs_no_variable_and_marks_its_file(tmp_path: Path, mode: RunMode) -> None:
    run = ingest(tmp_path, mode=mode, env={})
    assert (run.result.stop_reason, run.notes, len(run.source.requests)) == ("all_checked", [], 8)
    assert json.loads(state_paths(tmp_path).offers.read_text(encoding="utf-8"))["mode"] == mode


@pytest.mark.parametrize("mode", ["mock", "demo"])
def test_a_mock_or_demo_run_without_a_transport_raises_before_it_reads_a_file(tmp_path: Path, mode: RunMode) -> None:
    path = state_paths(tmp_path).offers
    path.parent.mkdir(parents=True)
    path.write_text("not json", encoding="utf-8")
    with pytest.raises(ValueError, match="transport"):
        run_ingestion(settings_of(), small_catalog(), data_dir=tmp_path, now=NOW, mode=mode, telemetry=None, env=ALLOW)


@pytest.mark.parametrize(("mode", "env"), [("live", {}), ("live", ALLOW), ("dry_run", {}), ("mock", {}), ("demo", {})])
def test_a_disabled_source_gets_no_request_and_the_guard_is_not_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: RunMode, env: dict[str, str]
) -> None:
    def guard(env: Mapping[str, str] | None = None) -> bool:
        raise AssertionError("the live guard was asked")

    monkeypatch.setattr(pipeline, "live_lookups_allowed", guard)
    store_offers(tmp_path, (trip(REK_SPRING), ago(20), [offer(REK_SPRING)]), mode=mode)
    run = ingest(tmp_path, mode=mode, env=env, settings=settings_of(OFF))
    assert (run.result.stop_reason, run.result.provider_status) == ("disabled", "disabled")
    assert (run.source.requests, run.notes) == ([], [DISABLED_NOTE])
    assert stored(tmp_path) == {REK_SPRING: (ago(20), ago(20), [500])}


# ---- before the loop ---------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["offers", "baselines"])
@pytest.mark.parametrize(("content", "error"), [("damaged", StateFileError), ("of a demo", StateModeError)])
def test_a_damaged_state_file_or_one_of_another_mode_ends_the_run(
    tmp_path: Path, name: str, content: str, error: type[Exception]
) -> None:
    path: Path = getattr(state_paths(tmp_path), name)
    if name == "offers":
        save_offers(path, OfferStore(), mode="demo", now=NOW)
    else:
        save_baselines(path, BaselineStore(), mode="demo", now=NOW)
    if content == "damaged":
        path.write_text("{", encoding="utf-8")
    before, source = path.read_bytes(), Source()
    with pytest.raises(StateFileError) as raised:
        ingest(tmp_path, source=source)
    assert raised.type is error
    assert (source.requests, path.read_bytes()) == ([], before)


def test_trips_that_start_again_are_noted_with_their_number_per_slot(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    changed = [(trip(key, LONGER), ago(9), [offer(key)]) for key in (LIM_SPRING, NCE_SPRING, LIM_LATER)]
    same = (trip(REK_LATER), ago(9), [offer(REK_LATER)])
    gone = (trip("REK:long_weekend", make_settings()), ago(9), [make_offer()])
    store_offers(tmp_path, *changed, same, gone)
    note = (
        "3 trips started again without stored prices (break_8@postgrad-2027: 1, break_8@spring-2027: 2): "
        "a trip rule or an airport changed"
    )
    assert ingest(tmp_path, env={}).notes == [note, GUARD_NOTE]
    warnings = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert warnings == [f"offers: {note}", f"kiwi: {GUARD_NOTE}"]
    assert stored(tmp_path) == {REK_LATER: (ago(9), ago(9), [500])}  # saved, although nothing was sent
    assert ingest(tmp_path, env={}).notes == [GUARD_NOTE]


def test_new_and_restarted_trips_are_asked_first_then_deals_then_the_oldest_attempt(tmp_path: Path) -> None:
    store_offers(
        tmp_path,
        (trip(NCE_LATER, LONGER), ago(1), [offer(NCE_LATER)]),  # it starts again
        (trip(LIM_LATER), ago(1), [offer(LIM_LATER, 400)]),  # a third below its usual price
        (trip(LIM_SPRING), ago(2), [offer(LIM_SPRING, 400)]),  # the same, but with only two earlier days
        (trip(NCE_SPRING), ago(50), None),
        (trip(REK_LATER), ago(30), [offer(REK_LATER)]),
    )  # and REK_SPRING was never asked for
    baselines = BaselineStore()
    for key, days in ((LIM_LATER, (17, 18, 19)), (LIM_SPRING, (18, 19, 20))):  # the 20th is the day of the run
        for day in days:
            baselines.observe(trip(key), f"2027-01-{day}", 600)
    save_baselines(state_paths(tmp_path).baselines, baselines, mode="live", now=NOW)
    asked = [record.trip for record in ingest(tmp_path).result.lookups if record.trip]
    assert asked == [REK_SPRING, NCE_LATER, LIM_LATER, NCE_SPRING, REK_LATER, LIM_SPRING]


# ---- failures of the source --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raised", "text"),
    [
        (RuntimeError(f"boom at {URL}/a?key=1 again"), "provider failed: RuntimeError: boom at again"),
        (KeyError(), "provider failed: KeyError"),
    ],
)
def test_an_exception_in_the_loop_ends_it_and_what_was_found_is_saved(
    tmp_path: Path, raised: Exception, text: str
) -> None:
    store_offers(tmp_path, (trip(NCE_SPRING), ago(30), [offer(NCE_SPRING)]))
    run = ingest(tmp_path, source=Source({5: raised}))  # the search for LIM_LATER
    result, doc = run.result, run.doc
    assert (result.provider_status, result.stop_reason, result.requests) == ("ok", None, 5)
    assert result.checked == {LIM_SPRING, REK_SPRING}
    assert stored(tmp_path) == {
        LIM_SPRING: (RUN_AT, RUN_AT, [403]),
        REK_SPRING: (RUN_AT, RUN_AT, [404]),
        NCE_SPRING: (ago(30), ago(30), [500]),
    }
    assert doc["health"] == {"status": "DEGRADED", "reasons": [f"kiwi failed: {text}"]}
    assert (doc["current"]["notes"], doc["providers"]["kiwi"]["last_error"]) == ([text], text)
    assert run.source.closed == 1


def test_an_exception_before_the_first_answer_is_an_error(tmp_path: Path) -> None:
    run = ingest(tmp_path, source=Source({1: RuntimeError("boom")}))
    assert (run.result.provider_status, run.result.checked, stored(tmp_path)) == ("error", frozenset(), {})


def test_an_exception_after_the_last_search_degrades_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def run(self: Any, *args: Any, **kwargs: Any) -> None:
        self.state.stop_reason = "all_checked"
        raise RuntimeError("boom")

    monkeypatch.setattr(pipeline.KiwiProvider, "run", run)
    doc = ingest(tmp_path).doc
    assert (doc["lookups"]["stop_reason"], doc["health"]["status"]) == ("all_checked", "DEGRADED")


@pytest.mark.parametrize(
    ("reply", "stop_reason", "status"),
    [
        (httpx.Response(403), "http_block", "blocked"),
        (httpx.Response(302, headers={"location": f"{URL}/login"}), "redirect", "blocked"),
        (httpx.Response(200, text="<html>Just a moment...</html>"), "bot_check", "blocked"),
        (httpx.ConnectError("no route"), "error_streak", "ok"),
        (httpx.Response(200, text="data: 7"), "error_streak", "ok"),
    ],
    ids=["403", "redirect", "bot check", "no connection", "no answer"],
)
def test_a_failure_of_the_source_never_raises(tmp_path: Path, reply: Any, stop_reason: str, status: str) -> None:
    source = Source(dict.fromkeys(range(5, 9), reply))
    run = ingest(tmp_path, settings=settings_of({"max_error_streak": 3}), source=source)
    assert (run.result.stop_reason, run.result.provider_status) == (stop_reason, status)
    assert run.result.checked == {LIM_SPRING, REK_SPRING}
    assert [prices for _, _, prices in stored(tmp_path).values() if prices] == [[403], [404]]
    assert (run.doc["health"]["status"], source.closed) == ("DEGRADED", 1)


# ---- what is saved and reported ----------------------------------------------------------------------


def test_without_persist_no_file_changes_and_the_result_has_the_offers(tmp_path: Path) -> None:
    path = store_offers(tmp_path, (trip(REK_SPRING), ago(20), [offer(REK_SPRING)]))
    before = path.read_bytes()
    run = ingest(tmp_path, mode="dry_run", persist=False)
    assert run.result.offers is not None and run.result.offers.trip_keys() == sorted(TRIPS)
    assert run.doc["freshness"]["trips_with_price"] == 6
    assert [file for file in tmp_path.rglob("*") if file.is_file()] == [path] and path.read_bytes() == before
    ingest(tmp_path / "empty", mode="dry_run", persist=False)
    assert not (tmp_path / "empty").exists()


def mixed_source() -> Source:
    """A trip with a price, one that fails, one without an offer, then a refusal: 3.6 seconds in 6 requests."""
    replies = {4: httpx.Response(502), 5: None, 6: httpx.Response(429)}
    return Source(replies, seconds=[0.1, 0.05, 2.0, 0.4, 0.9, 0.15])


def test_the_recorder_gets_every_request_the_counts_the_notes_and_the_freshness(tmp_path: Path) -> None:
    doc = ingest(tmp_path, source=mixed_source()).doc
    note = "HTTP 429 from the source after 6 requests"
    assert doc["providers"]["kiwi"] == {
        "status": "blocked", "last_ok_at": None, "last_error": note,
        "requests": {"total": 6, "ok": 4, "errors": 2, "http_429": 1},
        "latency_ms": {"n": 6, "avg": 600, "p50": 150, "p95": 2000, "max": 2000},
    }
    assert doc["current"]["notes"] == [note]
    assert doc["current"]["stages"] == {"lookups": {"requests": 6, "trips_checked": 2, "trips_priced": 1}}
    assert doc["lookups"] == {
        "attempted": 3, "found": 1, "empty": 1, "invalid": 0, "errors": 1, "follow_ups": 0,
        "trips_checked": 2, "trips_priced": 1, "median_answer_ms": 900, "stop_reason": "http_block",
        "loop_seconds": 18.6,  # with five pauses of 3 seconds
    }
    counts = {"trips_total": 6, "trips_with_price": 1, "never_checked": 3, "last_try_failed": 1, "checked_1d": 2}
    assert {key: doc["freshness"][key] for key in counts} == counts


def test_the_result_says_how_the_run_ended(tmp_path: Path) -> None:
    result = ingest(tmp_path, source=mixed_source()).result
    assert (result.provider, result.provider_status, result.stop_reason) == ("kiwi", "blocked", "http_block")
    assert (result.requests, result.trips_priced, result.loop_seconds) == (6, 1, 18.6)
    assert result.checked == {LIM_SPRING, NCE_SPRING}
    assert [(record.seq, record.trip, record.outcome, record.signal) for record in result.lookups] == [
        (1, None, None, None),
        (2, None, None, None),
        (3, LIM_SPRING, "found", None),
        (4, REK_SPRING, "error", None),
        (5, NCE_SPRING, "empty", None),
        (6, LIM_LATER, None, "http_block"),
    ]
    assert result.offers is not None
    assert result.offers.to_doc() == load_offers(state_paths(tmp_path).offers, mode="live").to_doc()


def test_a_run_that_sends_nothing_reports_the_stored_offers(tmp_path: Path) -> None:
    store_offers(tmp_path, (trip(REK_SPRING), ago(30), [offer(REK_SPRING)]))
    run = ingest(tmp_path, env={})
    result, freshness = run.result, run.doc["freshness"]
    assert (result.requests, result.trips_priced, result.loop_seconds) == (0, 0, 0.0)
    assert result.offers is not None and result.offers.trip_keys() == [REK_SPRING]
    assert (freshness["trips_with_price"], freshness["checked_1d"], freshness["checked_3d"]) == (1, 0, 1)
    assert (freshness["median_age_hours"], freshness["never_checked"]) == (30, 5)


def test_the_run_is_reported_even_when_saving_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: Any, **kwargs: Any) -> bool:
        raise OSError("disk full")

    monkeypatch.setattr(pipeline, "save_offers", fail)
    recorder = TelemetryRecorder(settings_of(), previous=None, started_at=NOW, mode="live")
    with pytest.raises(OSError, match="disk full"):
        ingest(tmp_path, source=mixed_source(), recorder=recorder)
    doc = telemetry_of(recorder)
    assert (doc["providers"]["kiwi"]["status"], doc["lookups"]["stop_reason"]) == ("blocked", "http_block")
    assert doc["current"]["stages"]["lookups"]["requests"] == 6
    assert doc["freshness"] is None  # it comes after the save


def test_a_run_without_a_recorder_gives_the_same_result_and_file(tmp_path: Path) -> None:
    result, source = ingest(tmp_path / "a", source=mixed_source()).result, mixed_source()
    alone = run_ingestion(
        settings_of(), small_catalog(), data_dir=tmp_path / "b", now=NOW, mode="live", telemetry=None,
        transport=source, env=ALLOW, sleep=source.clock.sleep, clock=source.clock,
    )
    assert (alone.lookups, alone.checked, alone.loop_seconds) == (result.lookups, result.checked, result.loop_seconds)
    assert stored(tmp_path / "b") == stored(tmp_path / "a") != {}


def test_the_log_has_a_line_per_request_and_no_url_or_body(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="skywatch")
    ingest(tmp_path, source=mixed_source())
    lines = [record.getMessage() for record in caplog.records if record.name.startswith("skywatch")]
    assert "kiwi: blocked, stopped on http_block after 6 requests in 18.6 s" in lines
    assert "kiwi: HTTP 429 from the source after 6 requests" in lines
    assert [line[:10] for line in lines if line.startswith("request ")] == [f"request {n}:" for n in range(1, 7)]
    assert not any(word in line for line in lines for word in ("example.test", "jsonrpc", "itineraries"))


def test_the_settings_of_the_source_reach_the_requests(tmp_path: Path) -> None:
    settings = settings_of({"user_agent": "Test/2.0", "timeout_seconds": 20, "min_gap_seconds": 5})
    source = ingest(tmp_path, settings=settings).source
    assert source.clock.sleeps == [5.0] * 7  # before every request but the first
    for request in source.requests:
        assert (request.method, str(request.url), request.headers["user-agent"]) == ("POST", URL, "Test/2.0")
        assert set(request.extensions["timeout"].values()) == {20}


def test_the_day_and_the_times_of_a_run_are_in_utc(tmp_path: Path) -> None:
    # Wednesday evening in Washington is Thursday, January 21, in UTC: too late for the weekend that begins then.
    evening = datetime(2027, 1, 20, 20, 30, 5, tzinfo=timezone(timedelta(hours=-5)))
    run = ingest(tmp_path, settings=settings_of(trips={"break_8": OFF, "break_11": OFF}), now=evening)
    assert " out 2027-01-28.." in next(record.search for record in run.result.lookups if record.trip)
    assert stored(tmp_path) == {"REK:long_weekend": ("2027-01-21T01:30:05Z", "2027-01-21T01:30:05Z", [])}
    assert '"updated_at":"2027-01-21T01:30:05Z"' in state_paths(tmp_path).offers.read_text(encoding="utf-8")
