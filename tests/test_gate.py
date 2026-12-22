"""The cadence gate (ARCHITECTURE.md §11.1): which runs count, when the next one is due, and the printed line.

The gate looks at the newest live run whose provider `kiwi` was ok, blocked or disabled. The next run is due from the
start of that run plus `cadence_hours` minus `tolerance_minutes`; with 6 hours and 30 minutes that is 5 h 30 min later.
"""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from skywatch.run import GateDecision, evaluate_gate
from skywatch.telemetry import load_telemetry
from skywatch.timeutil import iso_utc, parse_iso

START = "2026-12-22T07:17:42Z"
DUE_FROM = "2026-12-22T12:47:42Z"  # START + 5 h 30 min
NOTHING_COUNTS = "SkyWatch gate: due; no live run that counts"
DUE = f"SkyWatch gate: due; newest run that counts started {START}, due from {DUE_FROM}"
NOT_DUE = f"SkyWatch gate: not due; newest run that counts started {START}, due from {DUE_FROM}"


def record(started_at: str, status: str, *, health: str = "HEALTHY", mode: str = "live") -> dict[str, Any]:
    """The members of a run record that the gate can read, with the status of the provider `kiwi`."""
    return {
        "run_id": started_at,
        "started_at": started_at,
        "mode": mode,
        "status": health,
        "by_provider": {"kiwi": {"status": status}},
    }


def live_doc(*runs: dict[str, Any]) -> dict[str, Any]:
    return {"schema_version": 2, "mode": "live", "runs": list(runs)}


def gate(doc: dict[str, Any] | None, now: str, *, cadence: int = 6, tolerance: int = 30) -> GateDecision:
    return evaluate_gate(doc, now=parse_iso(now), cadence_hours=cadence, tolerance_minutes=tolerance)


@pytest.mark.parametrize(
    ("doc", "now", "line"),
    [
        pytest.param(None, "2026-12-22T07:17:42Z", NOTHING_COUNTS, id="first run"),
        pytest.param(live_doc(), "2026-12-22T07:17:42Z", NOTHING_COUNTS, id="no run stored"),
        pytest.param(
            {**live_doc(record(START, "ok")), "schema_version": 1},
            "2026-12-22T08:17:10Z",
            NOTHING_COUNTS,
            id="schema 1",
        ),
        pytest.param(
            live_doc(record("2026-12-22T06:17:20Z", "error"), record(START, "error", health="ERROR")),
            "2026-12-22T08:17:10Z",
            NOTHING_COUNTS,
            id="only failed runs",
        ),
        pytest.param(
            live_doc(record(START, "ok")),
            "2026-12-22T12:47:41Z",
            f"{NOT_DUE} (now 2026-12-22T12:47:41Z)",
            id="one second too early",
        ),
        pytest.param(live_doc(record(START, "ok")), DUE_FROM, DUE, id="exactly due"),
        pytest.param(
            live_doc(record(START, "blocked", health="DEGRADED")),
            "2026-12-22T08:17:10Z",
            f"{NOT_DUE} (now 2026-12-22T08:17:10Z)",
            id="a blocked run counts",
        ),
        pytest.param(
            live_doc(record(START, "disabled")),
            "2026-12-22T08:17:10Z",
            f"{NOT_DUE} (now 2026-12-22T08:17:10Z)",
            id="a disabled run counts",
        ),
        pytest.param(
            live_doc(record(START, "ok"), record("2026-12-22T13:17:20Z", "error", health="DEGRADED")),
            "2026-12-22T14:17:08Z",
            DUE,
            id="a failed run does not count",
        ),
        pytest.param(
            live_doc(record(START, "ok", health="ERROR")),
            "2026-12-22T08:17:10Z",
            f"{NOT_DUE} (now 2026-12-22T08:17:10Z)",
            id="an internal error after the searches counts",
        ),
        pytest.param(
            live_doc(record(START, "ok")),
            "2026-12-22T07:05:00Z",
            f"{NOT_DUE} (now 2026-12-22T07:05:00Z)",
            id="a clock behind the last run",
        ),
    ],
)
def test_truth_table(doc: dict[str, Any] | None, now: str, line: str) -> None:
    decision = gate(doc, now)

    counts = line != NOTHING_COUNTS
    assert decision == GateDecision(
        due=not line.startswith("SkyWatch gate: not due"),
        now=parse_iso(now),
        last_counting_start=parse_iso(START) if counts else None,
        due_from=parse_iso(DUE_FROM) if counts else None,
    )
    assert decision.line == line


@pytest.mark.parametrize(
    ("cadence", "tolerance", "due_from"),
    [
        (6, 0, "2026-12-22T13:17:42Z"),
        (6, 359, "2026-12-22T07:18:42Z"),
        (1, 30, "2026-12-22T07:47:42Z"),
        (24, 30, "2026-12-23T06:47:42Z"),
    ],
)
def test_the_schedule_settings_move_the_due_time(cadence: int, tolerance: int, due_from: str) -> None:
    early = iso_utc(parse_iso(due_from) - timedelta(seconds=1))

    assert not gate(live_doc(record(START, "ok")), early, cadence=cadence, tolerance=tolerance).due
    decision = gate(live_doc(record(START, "ok")), due_from, cadence=cadence, tolerance=tolerance)
    assert (decision.due, decision.due_from) == (True, parse_iso(due_from))


def test_hourly_triggers_give_one_run_about_every_six_hours() -> None:
    # GitHub starts the hourly trigger of :17 up to half an hour late. The tolerance keeps such a delay from
    # pushing the next run back by an hour.
    delays = [28, 0, 3, 1, 0, 12, 0, 5, 0, 0, 2, 9, 29, 0, 0, 7, 0, 1, 0, 4, 0, 0, 6, 0]
    runs: list[dict[str, Any]] = []
    for hour, delay in enumerate(delays):
        now = iso_utc(datetime(2026, 12, 22, hour, 17, 0, tzinfo=UTC) + timedelta(minutes=delay))
        if gate(live_doc(*runs), now).due:
            runs.append(record(now, "ok"))

    assert [run["started_at"] for run in runs] == [
        "2026-12-22T00:45:00Z",
        "2026-12-22T06:17:00Z",
        "2026-12-22T12:46:00Z",
        "2026-12-22T18:17:00Z",
    ]


def test_the_newest_run_that_counts_wins_in_any_order() -> None:
    doc = live_doc(
        record("2026-12-22T13:17:20Z", "disabled"),
        record(START, "ok"),
        record("2026-12-22T14:17:08Z", "error", health="DEGRADED"),
    )
    before = copy.deepcopy(doc)

    decision = gate(doc, "2026-12-22T15:17:00Z")

    assert decision.last_counting_start == parse_iso("2026-12-22T13:17:20Z")
    assert decision.due_from == parse_iso("2026-12-22T18:47:20Z")
    assert not decision.due
    assert doc == before


@pytest.mark.parametrize("mode", ["mock", "demo", "dry_run"])
def test_only_live_runs_of_a_live_document_count(mode: str) -> None:
    other_run = live_doc(record(START, "ok", mode=mode))
    other_document = {**live_doc(record(START, "ok")), "mode": mode}

    assert gate(other_run, "2026-12-22T08:17:10Z").line == NOTHING_COUNTS
    assert gate(other_document, "2026-12-22T08:17:10Z").line == NOTHING_COUNTS


def test_only_the_provider_kiwi_decides() -> None:
    run = {**record(START, "error"), "by_provider": {"other": {"status": "ok"}, "kiwi": {"status": "error"}}}

    assert gate(live_doc(run), "2026-12-22T08:17:10Z").line == NOTHING_COUNTS


def test_now_is_read_in_utc() -> None:
    decision = gate(live_doc(record(START, "ok")), "2026-12-22T13:17:05+01:00")

    assert decision.line == f"{NOT_DUE} (now 2026-12-22T12:17:05Z)"


def test_a_telemetry_file_that_cannot_be_used_makes_the_run_due(tmp_path: Path) -> None:
    unreadable = tmp_path / "unreadable.json"
    unreadable.write_text("{not json", encoding="utf-8")
    schema_1 = tmp_path / "schema_1.json"
    schema_1.write_text(json.dumps({**live_doc(record(START, "ok")), "schema_version": 1}), encoding="utf-8")

    for path in (tmp_path / "missing.json", unreadable, schema_1):
        assert gate(load_telemetry(path), "2026-12-22T08:17:10Z").line == NOTHING_COUNTS
