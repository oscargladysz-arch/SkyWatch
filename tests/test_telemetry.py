"""TelemetryRecorder, the health rules and the telemetry file (ARCHITECTURE.md §6.2, §9.3, §11.1, §15)."""

from __future__ import annotations

import json
import math
import random
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from skywatch import paths
from skywatch.history.statefile import StateModeError
from skywatch.models import HardStop, LookupRecord, Outcome, ProviderStatus, RunMode, StopReason
from skywatch.paths import SCHEMAS_DIR
from skywatch.telemetry import (
    TelemetryRecorder,
    bundle_mode_for,
    last_counting_start,
    latency_stats,
    load_telemetry,
    save_telemetry,
)
from skywatch.timeutil import iso_utc
from tests.fixtures.core import make_settings
from tests.fixtures.engine.factory import FIXTURE_DIR, telemetry_doc_fixture

KIWI = "kiwi"
START = datetime(2026, 12, 22, 7, 17, 42, tzinfo=UTC)
HOURS_6 = timedelta(hours=6)
FIXTURE_START = datetime(2027, 1, 20, 16, 17, 12, tzinfo=UTC)  # the run of telemetry_doc.json
NO_REQUESTS = {"total": 0, "ok": 0, "errors": 0, "http_429": 0}
NO_LATENCY = {"n": 0, "avg": 0, "p50": 0, "p95": 0, "max": 0}
NO_LOOKUPS = {
    "attempted": 0,
    "found": 0,
    "empty": 0,
    "invalid": 0,
    "errors": 0,
    "follow_ups": 0,
    "trips_checked": 0,
    "trips_priced": 0,
    "median_answer_ms": 0,
    "stop_reason": None,
    "loop_seconds": 0.0,
}
COVERAGE = {
    "nations_total": 119,
    "live": 0,
    "warming_up": 61,
    "no_data": 58,
    "gateway_mapped": 4,
    "cities_total": 119,
    "trips_total": 363,
    "trips_with_fares": 102,
    "trips_verified": 0,
    "trips_warming": 102,
}
STREAK = "5 failed requests in a row; last: HTTP 502"


def request(
    outcome: Outcome | None,
    ms: int = 1200,
    *,
    status: int | None = 200,
    follow_up: bool = False,
    signal: HardStop | None = None,
    trip: str | None = "REK:long_weekend",
) -> LookupRecord:
    """One request to the source."""
    return LookupRecord(
        seq=1,
        provider=KIWI,
        trip=trip,
        search="" if trip is None else "JFK out 2027-04-08..2027-06-24, 2-3 nights",
        follow_up=follow_up,
        outcome=outcome,
        signal=signal,
        http_status=status,
        latency_ms=ms,
        results=15 if outcome in ("found", "empty") else 0,
        fitting=1 if outcome == "found" else 0,
        cheapest=460 if outcome == "found" else None,
        error=None,
    )


OPENING = [request(None, 100, trip=None), request(None, 100, status=202, trip=None)]  # the two that open a session
FORBIDDEN = request(None, 100, status=403, signal="http_block")


def searches(*, found: int = 0, empty: int = 0, invalid: int = 0, error: int = 0) -> list[LookupRecord]:
    return [
        *[request("found")] * found,
        *[request("empty")] * empty,
        *[request("invalid", status=400)] * invalid,
        *[request("error", status=502)] * error,
    ]


def recorder(
    previous: dict[str, Any] | None = None, *, start: datetime = START, mode: RunMode = "live"
) -> TelemetryRecorder:
    return TelemetryRecorder(make_settings(), previous=previous, started_at=start, mode=mode)


def report(
    rec: TelemetryRecorder,
    status: ProviderStatus,
    stop_reason: StopReason | None,
    records: Sequence[LookupRecord] = (),
    *,
    error: str | None = None,
    crashed: bool | None = None,
) -> TelemetryRecorder:
    """What ingestion tells the recorder: every request, the status of the provider and the end of the loop."""
    for record in records:
        rec.record_lookup(record)
    rec.set_provider_status(KIWI, status, error=error, crashed=crashed)
    rec.set_lookup_run(stop_reason=stop_reason, loop_seconds=0.0, trips_checked=0, trips_priced=0)
    return rec


def finish(rec: TelemetryRecorder, **values: Any) -> dict[str, Any]:
    """The document of the run, five minutes after its start unless `values` say otherwise."""
    defaults = {
        "finished_at": rec.started_at + timedelta(minutes=5),
        "deals_found": 0,
        "alerts_sent": 0,
        "coverage": {},
        "baseline_maturity_pct": 0.0,
    }
    return rec.finalize(**{**defaults, **values})


# ---- numbers -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("samples", "avg", "p50", "p95", "highest"),
    [
        ([400, 100, 300, 200], 250, 200, 400, 400),
        ([1, 2], 2, 1, 2, 2),  # 1.5 is rounded up
        ([2, 3], 3, 2, 3, 3),  # 2.5 as well, not to the even number
        ([7.5], 8, 8, 8, 8),
        (range(1, 21), 11, 10, 19, 20),
        (range(1, 22), 11, 11, 20, 21),
        (range(1, 101), 51, 50, 95, 100),
        ([None, math.nan, math.inf, -5.0, 10.0], 10, 10, 10, 10),
    ],
)
def test_latency_stats(samples: Sequence[Any], avg: int, p50: int, p95: int, highest: int) -> None:
    usable = 1 if None in samples else len(samples)

    assert latency_stats(samples) == {"n": usable, "avg": avg, "p50": p50, "p95": p95, "max": highest}


def test_latency_stats_without_a_sample_are_zero() -> None:
    assert latency_stats([]) == NO_LATENCY


def test_a_percentile_is_the_lowest_sample_that_covers_its_share() -> None:
    rng = random.Random(20261222)
    for _ in range(300):
        samples = [rng.randint(300, 2500) for _ in range(rng.randint(1, 60))]
        stats = latency_stats(samples)
        for percent in (50, 95):
            covering = [x for x in samples if 100 * sum(y <= x for y in samples) >= percent * len(samples)]
            assert stats[f"p{percent}"] == min(covering)


# ---- requests and searches -----------------------------------------------------------------------


def test_every_request_counts_and_only_those_with_an_outcome_are_searches() -> None:
    records = [
        *OPENING,
        request("found", 900),
        request("empty", 1500),
        request("found", 700, follow_up=True),
        request("invalid", 300),  # an answer that says the search failed comes with HTTP 200
        request("invalid", 200, status=404),
        request("error", 5000, status=502, follow_up=True),
        request("error", 60000, status=None),  # no answer in time
        request(None, 150, status=429, follow_up=True, signal="http_block"),  # ends the run, so it is no search
    ]
    rec = report(recorder(), "blocked", "http_block", records)
    rec.set_lookup_run(stop_reason="http_block", loop_seconds=96.25, trips_checked=2, trips_priced=1)
    run = finish(rec)["current"]

    assert run["requests"] == {"total": 10, "ok": 6, "errors": 4, "http_429": 1}
    assert run["latency_ms"] == {"n": 10, "avg": 6895, "p50": 300, "p95": 60000, "max": 60000}
    assert run["by_provider"] == {
        KIWI: {"status": "blocked", "requests": run["requests"], "latency_ms": run["latency_ms"]}
    }
    assert run["lookups"] == {
        "attempted": 7,
        "found": 2,
        "empty": 1,
        "invalid": 2,
        "errors": 2,
        "follow_ups": 2,
        "trips_checked": 2,
        "trips_priced": 1,
        "median_answer_ms": 900,  # of 700, 900 and 1500
        "stop_reason": "http_block",
        "loop_seconds": 96.3,
    }


@pytest.mark.parametrize(
    ("status", "counter"),
    [(200, "ok"), (202, "ok"), (299, "ok"), (199, "errors"), (302, "errors"), (404, "errors"), (None, "errors")],
)
def test_only_a_2xx_answer_is_ok(status: int | None, counter: str) -> None:
    rec = recorder()
    rec.record_lookup(request(None, status=status, trip=None))

    assert rec.interim()["requests"] == {**NO_REQUESTS, "total": 1, counter: 1}


@pytest.mark.parametrize(
    ("records", "median"),
    [
        ([], 0),
        ([request("invalid", 300), request("error", 60000, status=None), FORBIDDEN], 0),
        ([request("found", 1400), request("empty", 600), request("found", 900), request("empty", 2000)], 900),
        ([*OPENING, request("found", 1400), request("error", 60000, status=None)], 1400),
    ],
)
def test_the_median_answer_time_is_that_of_the_answered_searches(records: list[LookupRecord], median: int) -> None:
    rec = recorder()
    for record in records:
        rec.record_lookup(record)

    assert rec.interim()["lookups"]["median_answer_ms"] == median


# ---- the document --------------------------------------------------------------------------------


def test_the_document_of_a_run() -> None:
    freshness = telemetry_doc_fixture()["freshness"]
    rec = recorder(start=START + timedelta(microseconds=400_000))  # times are cut to whole seconds
    report(rec, "ok", "all_checked", [*OPENING, *searches(found=1, empty=1)])
    rec.set_lookup_run(stop_reason="all_checked", loop_seconds=11.6, trips_checked=2, trips_priced=1)
    rec.note("1 itinerary skipped (unexpected format)")
    rec.add_stage("lookups", requests=4, trips_checked=2, trips_priced=1)
    rec.set_freshness(freshness)

    doc = finish(
        rec,
        finished_at=START + timedelta(seconds=12, microseconds=700_000),
        deals_found=2,
        alerts_sent=1,
        coverage=COVERAGE,
        baseline_maturity_pct=12.25,
    )

    requests = {"total": 4, "ok": 4, "errors": 0, "http_429": 0}
    latency = {"n": 4, "avg": 650, "p50": 100, "p95": 1200, "max": 1200}
    lookups = {
        **NO_LOOKUPS,
        "attempted": 2,
        "found": 1,
        "empty": 1,
        "trips_checked": 2,
        "trips_priced": 1,
        "median_answer_ms": 1200,
        "stop_reason": "all_checked",
        "loop_seconds": 11.6,
    }
    run = {
        "run_id": "2026-12-22T07:17:42Z",
        "started_at": "2026-12-22T07:17:42Z",
        "finished_at": "2026-12-22T07:17:54Z",
        "duration_s": 12.0,
        "mode": "live",
        "status": "HEALTHY",
        "reasons": [],
        "requests": requests,
        "latency_ms": latency,
        "by_provider": {KIWI: {"status": "ok", "requests": requests, "latency_ms": latency}},
        "stages": {"lookups": {"requests": 4, "trips_checked": 2, "trips_priced": 1}},
        "lookups": lookups,
        "deals_found": 2,
        "alerts_sent": 1,
        "coverage": COVERAGE,
        "baseline_maturity_pct": 12.3,
        "notes": ["1 itinerary skipped (unexpected format)"],
    }
    assert doc == {
        "schema_version": 2,
        "mode": "live",
        "generated_at": "2026-12-22T07:17:54Z",
        "health": {"status": "HEALTHY", "reasons": []},
        "schedule": {
            "cron": "17 * * * *",
            "cadence_hours": 6,
            "tolerance_minutes": 30,
            "last_run_at": "2026-12-22T07:17:42Z",
            "last_counting_run_at": "2026-12-22T07:17:42Z",
            "due_from": "2026-12-22T12:47:42Z",
        },
        "current": run,
        "runs": [run],
        "providers": {
            KIWI: {
                "status": "ok",
                "last_ok_at": "2026-12-22T07:17:54Z",
                "last_error": None,
                "requests": requests,
                "latency_ms": latency,
            }
        },
        "lookups": lookups,
        "freshness": freshness,
        "coverage": COVERAGE,
        "baseline_maturity_pct": 12.3,
    }


def test_the_documents_of_all_kinds_of_runs_match_the_schema() -> None:
    schema = json.loads((SCHEMAS_DIR / "telemetry.schema.json").read_text(encoding="utf-8"))
    first = finish(report(recorder(), "ok", "request_budget", [*OPENING, *searches(found=9, error=3)]))
    failed = recorder(first, start=START + HOURS_6)
    failed.mark_failed("internal error: KeyError: 'REK'")
    failed.set_provider_status(KIWI, "error", error="internal error: KeyError: 'REK'")
    documents = [
        first,
        finish(failed),
        finish(report(recorder(telemetry_doc_fixture()), "blocked", "http_block", [FORBIDDEN], error="HTTP 403")),
        finish(report(recorder(mode="dry_run"), "disabled", "disabled")),
        finish(report(recorder(mode="demo"), "ok", "time_budget", searches(empty=12))),
    ]

    assert [error.message for doc in documents for error in Draft202012Validator(schema).iter_errors(doc)] == []


def test_a_coverage_holds_exactly_its_ten_counters() -> None:
    doc = finish(recorder(), coverage={"trips_total": 363, "unknown": 5})

    assert doc["coverage"] == doc["current"]["coverage"] == {**dict.fromkeys(COVERAGE, 0), "trips_total": 363}


def test_a_stage_adds_up_its_counts_and_keeps_the_last_flag() -> None:
    rec = recorder()
    rec.add_stage("lookups", requests=3, trips_checked=1)
    rec.add_stage("lookups", requests=2, closed=True)
    rec.add_stage("lookups", closed=False)
    rec.add_stage("engine", trips=363)

    stages = finish(rec)["current"]["stages"]

    assert stages == {"lookups": {"requests": 5, "trips_checked": 1, "closed": False}, "engine": {"trips": 363}}
    assert type(stages["lookups"]["closed"]) is bool


def test_at_most_40_notes_of_at_most_300_characters_on_one_line() -> None:
    rec = recorder()
    for note in ("x" * 300, "y" * 301, "two\n  lines", " \n "):  # the last one is empty and left out
        rec.note(note)
    for number in range(4, 50):
        rec.note(f"note {number}")

    notes = finish(rec)["current"]["notes"]

    assert notes[:3] == ["x" * 300, "y" * 297 + "...", "two lines"]
    assert (len(notes), notes[3], notes[-1]) == (40, "note 4", "note 40")


# ---- what a document takes over from the one before ----------------------------------------------


def test_the_newest_60_runs_are_kept_oldest_first() -> None:
    previous = telemetry_doc_fixture()
    starts = [iso_utc(START + n * HOURS_6) for n in range(61)]
    previous["runs"] = [{**previous["runs"][0], "run_id": at, "started_at": at} for at in starts[:60]]

    doc = finish(report(recorder(previous, start=START + 60 * HOURS_6), "ok", "all_checked", searches(found=1)))

    assert [run["run_id"] for run in doc["runs"]] == starts[1:]
    assert doc["runs"][-1] == doc["current"]


def test_a_run_replaces_the_one_that_started_at_the_same_time() -> None:
    first = finish(report(recorder(), "ok", "all_checked", searches(found=1)))
    second = finish(report(recorder(first, start=START + HOURS_6), "error", "error_streak", searches(error=5)))

    doc = finish(report(recorder(second, start=START + HOURS_6), "ok", "all_checked", searches(found=2)))

    assert [(run["run_id"], run["lookups"]["attempted"]) for run in doc["runs"]] == [
        ("2026-12-22T07:17:42Z", 1),
        ("2026-12-22T13:17:42Z", 2),
    ]


def test_last_ok_at_and_last_error_over_a_row_of_runs() -> None:
    blocked, timeout = "HTTP 403 from the source after 1 request", "ReadTimeout: timed out"
    crash = "internal error: OSError: disk full"
    answered, unanswered = searches(found=1), searches(invalid=2)
    # Status, stop reason, requests and error text of each run; then the error text the document shows, and which
    # run finished last with an answer.
    runs: list[tuple[ProviderStatus, StopReason | None, list[LookupRecord], str | None, str | None, int | None]] = [
        ("error", "error_streak", searches(error=5), STREAK, STREAK, None),
        ("ok", "request_budget", answered, None, None, 1),
        ("blocked", "http_block", [FORBIDDEN], blocked, blocked, 1),
        ("disabled", "disabled", [], None, blocked, 1),  # sent nothing, so it says nothing about the source
        ("ok", "all_checked", [], None, blocked, 1),
        ("ok", "all_checked", unanswered, timeout, timeout, 1),  # ok, but no search was answered
        ("blocked", "bot_check", [*answered, FORBIDDEN], "bot-check page", "bot-check page", 1),
        ("ok", "error_streak", [*answered, *searches(error=5)], STREAK, STREAK, 7),
        ("error", None, [], crash, crash, 7),  # ingestion failed before the first request
        ("ok", "time_budget", answered, None, None, 9),
    ]
    doc = None
    for number, (status, stop_reason, records, error, last_error, last_ok) in enumerate(runs):
        rec = recorder(doc, start=START + number * HOURS_6)
        doc = finish(report(rec, status, stop_reason, records, error=error))
        ok_at = None if last_ok is None else iso_utc(START + last_ok * HOURS_6 + timedelta(minutes=5))
        assert (doc["providers"][KIWI]["last_ok_at"], doc["providers"][KIWI]["last_error"]) == (ok_at, last_error)
        assert doc["providers"][KIWI]["status"] == status


def test_the_freshness_of_the_newest_run_that_computed_it_stays() -> None:
    freshness = telemetry_doc_fixture()["freshness"]
    failed = finish(report(recorder(), "error", None))
    assert (failed["freshness"], failed["lookups"]) == (None, NO_LOOKUPS)

    rec = report(recorder(failed, start=START + HOURS_6), "ok", "request_budget", searches(found=1))
    rec.set_freshness(freshness)
    computed = finish(rec)
    assert computed["freshness"] == freshness

    failed_again = finish(report(recorder(computed, start=START + 2 * HOURS_6), "error", None))
    assert failed_again["freshness"] == freshness


def test_the_schedule_follows_the_newest_run_that_counts() -> None:
    def schedule(status: ProviderStatus, start: str, previous: dict[str, Any] | None) -> tuple[Any, ...]:
        at = datetime.fromisoformat(start)
        documents.append(finish(report(recorder(previous, start=at), status, None)))
        block = documents[-1]["schedule"]
        return block["last_run_at"], block["last_counting_run_at"], block["due_from"]

    documents: list[dict[str, Any]] = []
    ok, failed, blocked = "2026-12-22T07:17:42Z", "2026-12-22T13:17:20Z", "2026-12-22T14:17:08Z"

    assert schedule("error", ok, None) == (ok, None, None)
    assert schedule("ok", ok, None) == (ok, ok, "2026-12-22T12:47:42Z")
    assert schedule("error", failed, documents[-1]) == (failed, ok, "2026-12-22T12:47:42Z")
    assert schedule("blocked", blocked, documents[-1]) == (blocked, blocked, "2026-12-22T19:47:08Z")


@pytest.mark.parametrize("mode", ["mock", "demo"])
def test_a_mock_or_demo_document_is_never_due(mode: RunMode) -> None:
    doc = finish(report(recorder(mode=mode), "ok", "all_checked", searches(found=1)))

    assert (doc["mode"], doc["current"]["mode"]) == (mode, mode)
    assert doc["schedule"]["last_run_at"] == "2026-12-22T07:17:42Z"
    assert (doc["schedule"]["last_counting_run_at"], doc["schedule"]["due_from"]) == (None, None)


def test_a_dry_run_reads_the_live_document_and_does_not_count() -> None:
    rec = recorder(telemetry_doc_fixture(), start=FIXTURE_START + HOURS_6, mode="dry_run")

    doc = finish(report(rec, "ok", "all_checked", searches(found=1)))

    assert (rec.bundle_mode, doc["mode"]) == ("live", "live")
    assert [run["mode"] for run in doc["runs"]] == ["live", "dry_run"]
    assert doc["schedule"]["last_run_at"] == "2027-01-20T22:17:12Z"
    assert doc["schedule"]["last_counting_run_at"] == "2027-01-20T16:17:12Z"


@pytest.mark.parametrize(
    ("changes", "mode"),
    [
        ({}, "mock"),
        ({}, "demo"),
        ({"mode": "mock"}, "live"),
        ({"schema_version": 1}, "live"),
        ({"runs": None, "providers": [KIWI], "freshness": "fresh"}, "live"),
        ({"runs": ["run", None], "providers": {KIWI: "ok"}, "freshness": None}, "live"),
        ({"runs": [], "providers": {KIWI: {"last_ok_at": 5, "last_error": ["x"]}}, "freshness": None}, "live"),
    ],
    ids=["live for mock", "live for demo", "mock for live", "schema 1", "no blocks", "broken entries", "broken values"],
)
def test_nothing_is_taken_over_from_a_document_that_does_not_fit(changes: dict[str, Any], mode: RunMode) -> None:
    previous = {**telemetry_doc_fixture(), **changes}

    doc = finish(report(recorder(previous, start=FIXTURE_START + HOURS_6, mode=mode), "disabled", "disabled"))

    assert [run["run_id"] for run in doc["runs"]] == ["2027-01-20T22:17:12Z"]
    assert (doc["providers"][KIWI]["last_ok_at"], doc["providers"][KIWI]["last_error"]) == (None, None)
    assert doc["freshness"] is None


# ---- health --------------------------------------------------------------------------------------


HEALTHY: dict[str, tuple[ProviderStatus, StopReason, list[LookupRecord]]] = {
    "the request budget is a normal end": ("ok", "request_budget", searches(found=60, empty=70)),
    "so is the time budget": ("ok", "time_budget", searches(found=10)),
    "nothing to ask": ("ok", "all_checked", []),
    "disabled": ("disabled", "disabled", []),
    "9 searches and none found a price": ("ok", "all_checked", searches(empty=9)),
    "8 of 9 searches failed": ("ok", "all_checked", searches(found=1, invalid=4, error=4)),
    "1 of 10 searches found a price": ("ok", "all_checked", searches(found=1, empty=9)),
    "4 of 10 searches failed": ("ok", "all_checked", searches(found=6, invalid=2, error=2)),
    "5 of 11 searches failed": ("ok", "all_checked", searches(found=6, invalid=2, error=3)),
}


@pytest.mark.parametrize(("status", "stop_reason", "records"), HEALTHY.values(), ids=HEALTHY)
def test_a_healthy_run(status: ProviderStatus, stop_reason: StopReason, records: list[LookupRecord]) -> None:
    doc = finish(report(recorder(), status, stop_reason, records))

    assert doc["health"] == {"status": "HEALTHY", "reasons": []}


CRASH = "provider failed: RuntimeError: boom"  # the error text of a run whose provider ended on an exception
DEGRADED: dict[str, tuple[ProviderStatus, StopReason, list[LookupRecord], str | None, list[str]]] = {
    "blocked at the first request": (
        "blocked", "http_block", [FORBIDDEN], "HTTP 403 from the source after 1 request",
        ["kiwi blocked the run: http_block after 1 request"],
    ),
    "blocked after answers, the opening requests counted": (
        "blocked", "bot_check", [*OPENING, *searches(found=2), request(None, signal="bot_check")], "bot-check page",
        ["kiwi blocked the run: bot_check after 5 requests"],
    ),
    "failed without an answer": (
        "error", "error_streak", [request(None, status=502, trip=None)] * 5, STREAK,
        [f"kiwi failed: {STREAK}"],
    ),
    "out of time without an answer": (
        "error", "time_budget", searches(error=2), "HTTP 502",
        ["kiwi failed: HTTP 502"],
    ),
    "an error streak after answers": (
        "ok", "error_streak", searches(found=6, error=5), STREAK,
        [f"kiwi failed: {STREAK}"],
    ),
    "a crash after answers": (
        "ok", "request_budget", searches(found=3), CRASH,
        [f"kiwi failed: {CRASH}"],
    ),
    "10 searches without a price": (
        "ok", "all_checked", searches(empty=10), None,
        ["10 searches and none found a price"],
    ),
    "exactly half of 10 searches failed": (
        "ok", "all_checked", searches(found=5, invalid=3, error=2), None,
        ["5 of 10 searches failed"],
    ),
    "6 of 11 searches failed": (
        "ok", "request_budget", searches(found=5, error=6), None,
        ["6 of 11 searches failed"],
    ),
    "both rules about the outcomes": (
        "ok", "all_checked", searches(empty=6, invalid=6), None,
        ["12 searches and none found a price", "6 of 12 searches failed"],
    ),
    "a streak and both rules about the outcomes": (
        "ok", "error_streak", searches(empty=5, error=5), STREAK,
        [f"kiwi failed: {STREAK}", "10 searches and none found a price", "5 of 10 searches failed"],
    ),
    "blocked, crashed and without a price": (
        "blocked", "http_block", [*searches(empty=10), FORBIDDEN], CRASH,
        [
            "kiwi blocked the run: http_block after 11 requests",
            f"kiwi failed: {CRASH}",
            "10 searches and none found a price",
        ],
    ),
}


@pytest.mark.parametrize(
    ("status", "stop_reason", "records", "error", "reasons"), DEGRADED.values(), ids=DEGRADED
)
def test_a_degraded_run_gives_every_reason_that_applies(
    status: ProviderStatus,
    stop_reason: StopReason,
    records: list[LookupRecord],
    error: str | None,
    reasons: list[str],
) -> None:
    rec = report(recorder(), status, stop_reason, records, error=error, crashed=error == CRASH)
    interim = rec.interim()

    doc = finish(rec)

    assert doc["health"] == {"status": "DEGRADED", "reasons": reasons}
    assert (doc["current"]["status"], doc["current"]["reasons"]) == ("DEGRADED", reasons)
    assert (interim["status"], interim["reasons"]) == ("DEGRADED", reasons)


def test_an_internal_error_comes_first_and_makes_the_run_an_error() -> None:
    failed = "internal error: KeyError: 'REK'"
    alone = report(recorder(), "ok", "request_budget", searches(found=3))
    alone.mark_failed(failed)
    doc = finish(alone)
    assert doc["health"] == {"status": "ERROR", "reasons": [failed]}
    assert doc["current"]["status"] == "ERROR"
    # The searches of the run went through, so it counts for the gate.
    assert doc["schedule"]["last_counting_run_at"] == "2026-12-22T07:17:42Z"

    with_others = report(recorder(), "ok", "error_streak", searches(empty=5, error=5), error=STREAK)
    with_others.mark_failed("replaced by the next call")
    with_others.mark_failed(failed)
    assert finish(with_others)["health"] == {
        "status": "ERROR",
        "reasons": [
            failed,
            f"kiwi failed: {STREAK}",
            "10 searches and none found a price",
            "5 of 10 searches failed",
        ],
    }


def test_error_texts_are_cut_like_notes() -> None:
    rec = report(recorder(), "error", None, error="first line\n" + "x" * 400)
    rec.mark_failed("internal error: first line\n" + "x" * 400)

    doc = finish(rec)

    assert doc["providers"][KIWI]["last_error"] == "first line " + "x" * 286 + "..."
    assert doc["health"]["reasons"][0] == "internal error: first line " + "x" * 270 + "..."


def test_a_later_report_keeps_the_crash_unless_it_says_otherwise() -> None:
    rec = report(recorder(), "ok", "request_budget", searches(found=1), error=CRASH, crashed=True)

    rec.set_provider_status(KIWI, "ok", error="internal error: OSError: disk full")
    assert rec.interim()["reasons"] == ["kiwi failed: internal error: OSError: disk full"]

    rec.set_provider_status(KIWI, "ok", crashed=False)
    assert rec.interim()["reasons"] == []


def test_the_interim_view_knows_what_was_recorded_so_far() -> None:
    rec = recorder()
    assert rec.interim() == {
        "status": "HEALTHY",
        "reasons": [],
        "requests": NO_REQUESTS,
        "latency_ms": NO_LATENCY,
        "lookups": NO_LOOKUPS,
    }

    for record in [*OPENING, *searches(empty=10)]:
        rec.record_lookup(record)

    interim = rec.interim()
    assert (interim["status"], interim["reasons"]) == ("DEGRADED", ["10 searches and none found a price"])
    assert interim["requests"] == {"total": 12, "ok": 12, "errors": 0, "http_429": 0}
    assert (interim["latency_ms"]["n"], interim["lookups"]["empty"]) == (12, 10)


def test_the_provider_has_no_status_until_it_is_reported() -> None:
    rec = recorder()
    rec.record_lookup(request("found"))
    assert rec.provider_status(KIWI) is None

    rec.set_provider_status(KIWI, "blocked")
    assert rec.provider_status(KIWI) == "blocked"


@pytest.mark.parametrize(
    ("mode", "expected"), [("live", "live"), ("dry_run", "live"), ("mock", "mock"), ("demo", "demo")]
)
def test_the_mode_of_the_state_files_and_bundles(mode: RunMode, expected: str) -> None:
    assert bundle_mode_for(mode) == expected


# ---- the start that the gate reads (more in test_gate.py) ----------------------------------------


def test_the_gate_reads_the_document_of_a_run() -> None:
    assert last_counting_start(telemetry_doc_fixture()) == FIXTURE_START
    assert last_counting_start(None) is None


def test_broken_run_records_do_not_count_and_never_raise() -> None:
    doc = telemetry_doc_fixture()
    run = doc["runs"][0]
    broken: list[Any] = [
        None,
        "run",
        {"mode": "live"},
        {**run, "by_provider": []},
        {**run, "by_provider": {KIWI: "ok"}},
        {**run, "by_provider": {KIWI: {"status": ["ok"]}}},
        {**run, "started_at": "not a time"},
        {**run, "started_at": 1800461832},
        {**run, "started_at": "0001-01-01T00:00:00+01:00"},  # its time in UTC lies before the first year
    ]

    assert last_counting_start({**doc, "runs": broken}) is None
    assert last_counting_start({**doc, "runs": [*broken, run, *broken]}) == FIXTURE_START
    assert last_counting_start({**doc, "runs": {"a": run}}) is None


# ---- the file ------------------------------------------------------------------------------------


def test_a_file_that_is_no_telemetry_document_reads_as_none(tmp_path: Path) -> None:
    assert load_telemetry(FIXTURE_DIR / "telemetry_doc.json") == telemetry_doc_fixture()
    assert load_telemetry(tmp_path / "missing.json") is None
    assert load_telemetry(tmp_path) is None
    path = tmp_path / "telemetry.json"
    schema_1 = json.dumps({**telemetry_doc_fixture(), "schema_version": 1}).encode()
    for content in (b"{not json", b"\xff\xfe\x00", b"[" * 100_000, b"[]", schema_1):
        path.write_bytes(content)
        assert load_telemetry(path) is None


def test_a_document_that_is_not_live_never_gets_into_the_live_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    monkeypatch.setattr(paths, "DATA_DIR", data)
    monkeypatch.setattr(paths, "DEMO_DATA_DIR", data / "demo")
    live = telemetry_doc_fixture()
    mock = {**live, "mode": "mock"}

    for folder in (data, data / "state"):
        with pytest.raises(StateModeError):
            save_telemetry(folder / "telemetry.json", mock)
    assert not data.exists()

    assert save_telemetry(data / "demo" / "mock" / "telemetry.json", mock) is True
    assert save_telemetry(data / "telemetry.json", live) is True


def test_the_file_holds_one_run_per_line_and_changes_only_with_the_document(tmp_path: Path) -> None:
    rec = recorder(telemetry_doc_fixture(), start=FIXTURE_START + HOURS_6)
    doc = finish(report(rec, "ok", "all_checked", searches(found=1)))
    path = tmp_path / "data" / "telemetry.json"

    assert save_telemetry(path, doc) is True
    assert save_telemetry(path, doc) is False

    lines = path.read_text(encoding="utf-8").splitlines()
    first = lines.index('"runs":[')
    assert [json.loads(line.rstrip(",")) for line in lines[first + 1 : first + 3]] == doc["runs"]
    assert lines[first + 3] == "],"
    assert load_telemetry(path) == doc
