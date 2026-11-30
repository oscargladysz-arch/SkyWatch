"""Telemetry recorder (ARCHITECTURE.md §9.3, §13, §15): percentiles, health, run history, persistence."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from skywatch.config import Settings, load_settings
from skywatch.paths import DATA_DIR, SCHEMAS_DIR
from skywatch.telemetry import TelemetryRecorder, latency_stats, load_telemetry, save_telemetry
from skywatch.timeutil import cron_minute, iso_utc, next_cadence_run, parse_iso

STARTED = datetime(2026, 11, 29, 18, 0, 7, tzinfo=UTC)
FINISHED = STARTED + timedelta(minutes=3, seconds=41)
ORIGINS = ("EWR", "JFK", "PHL", "IAD", "BWI", "DCA")
COVERAGE = {
    "nations_total": 167, "live": 0, "warming_up": 120, "no_data": 47, "gateway_mapped": 4,
    "cities_total": 336, "routes_total": 2016, "routes_with_fares": 1500, "routes_verified": 0, "routes_warming": 1500,
}
AIRPORT_ROUTES = {o: {"routes_tracked": 336, "routes_with_fares": 250, "routes_verified": 0} for o in ORIGINS}


@pytest.fixture(scope="module")
def settings() -> Settings:
    return load_settings()


def recorder(settings: Settings, previous: dict | None = None, mode: str = "live", started: datetime = STARTED) -> TelemetryRecorder:
    return TelemetryRecorder(settings, previous=previous, started_at=started, mode=mode)  # type: ignore[arg-type]


def finalize(tel: TelemetryRecorder, finished: datetime = FINISHED) -> dict[str, Any]:
    return tel.finalize(
        finished_at=finished, fares_found=10, routes_updated=8, deals_found=2, alerts_sent=1,
        coverage=COVERAGE, baseline_maturity_pct=12.345, airport_routes=AIRPORT_ROUTES,
    )


def requests(tel: TelemetryRecorder, n_ok: int, n_err: int = 0, *, origin: str = "JFK", provider: str = "travelpayouts",
             latency: float = 100.0, http_429: int = 0) -> None:
    for i in range(n_ok + n_err):
        tel.record_request(provider=provider, endpoint="prices_for_dates", origin=origin, status_code=200 if i < n_ok else 500,
                           latency_ms=latency, ok=i < n_ok, attempts=1 + (http_429 if i == 0 else 0),
                           http_429=http_429 if i == 0 else 0, error=None if i < n_ok else "HTTP 500")


# ---- latency stats ---------------------------------------------------------------------------------
def test_latency_stats_nearest_rank() -> None:
    assert latency_stats(list(range(1, 101))) == {"n": 100, "avg": 51, "p50": 50, "p95": 95, "max": 100}  # avg 50.5 rounds up
    assert latency_stats([]) == {"n": 0, "avg": 0, "p50": 0, "p95": 0, "max": 0}
    assert latency_stats([412.6]) == {"n": 1, "avg": 413, "p50": 413, "p95": 413, "max": 413}
    assert latency_stats([900, 100, 300, 200]) == {"n": 4, "avg": 375, "p50": 200, "p95": 900, "max": 900}
    twenty = [float(x) for x in range(10, 210, 10)]
    assert latency_stats(twenty)["p95"] == 190  # rank ceil(0.95 * 20) = 19
    assert latency_stats([5, float("nan"), -1, 15])["n"] == 2  # junk samples ignored
    assert all(isinstance(v, int) for v in latency_stats([1.5, 2.5, 3.5]).values())


# ---- counting & health (§15) ------------------------------------------------------------------------
def test_counts_and_success(settings: Settings) -> None:
    tel = recorder(settings)
    requests(tel, 37, 3, http_429=2)
    snap = tel.interim()
    assert set(snap) == {"requests", "latency_ms", "success_pct", "status"}
    assert snap["requests"] == {"total": 40, "ok": 37, "errors": 3, "http_429": 2, "retries": 2}
    assert snap["success_pct"] == 92.5


def test_healthy(settings: Settings) -> None:
    tel = recorder(settings)
    requests(tel, 50)
    tel.set_provider_status("travelpayouts", "ok")
    tel.set_provider_status("serpapi", "not_configured")
    assert finalize(tel)["health"] == {"status": "HEALTHY", "reasons": []}


@pytest.mark.parametrize(
    ("ok", "err", "status", "reason"),
    [
        (170, 30, "DEGRADED", "15.0% of requests failed"),  # 85.0% < 90
        (185, 15, "HEALTHY", None),  # 92.5% success: above the DEGRADED threshold
        (90, 10, "HEALTHY", None),  # exactly 90.0% is not below 90
        (99, 101, "ERROR", "50.5% of requests failed"),  # 49.5% < 50
        (40, 60, "ERROR", "60.0% of requests failed"),
    ],
)
def test_success_thresholds(settings: Settings, ok: int, err: int, status: str, reason: str | None) -> None:
    tel = recorder(settings)
    requests(tel, ok, err)
    tel.set_provider_status("travelpayouts", "degraded" if err else "ok")
    health = finalize(tel)["health"]
    assert health["status"] == status
    assert health["reasons"] == ([reason] if reason else [])


def test_missing_token_is_error(settings: Settings) -> None:
    tel = recorder(settings)
    tel.set_provider_status("travelpayouts", "not_configured")
    doc = finalize(tel)
    assert doc["health"] == {"status": "ERROR", "reasons": ["TRAVELPAYOUTS_TOKEN not configured"]}
    assert doc["current"]["success_pct"] == 0.0 and doc["current"]["requests"]["total"] == 0
    assert all(a["status"] == "ERROR" for a in doc["airports"].values())


def test_degraded_causes(settings: Settings) -> None:
    tel = recorder(settings)
    requests(tel, 100, http_429=3)
    tel.set_provider_status("travelpayouts", "ok")
    tel.set_provider_status("serpapi", "error", error="auth: SERPAPI_KEY rejected")
    tel.add_stage("gapfill", skipped_auth=12)
    health = finalize(tel)["health"]
    assert health["status"] == "DEGRADED"
    assert health["reasons"] == [
        "3 HTTP 429 responses",
        "SerpApi error: auth: SERPAPI_KEY rejected",
        "Gap-fill skipped 12 routes after an auth failure",
    ]


def test_mark_failed_forces_error(settings: Settings) -> None:
    tel = recorder(settings)
    requests(tel, 10)
    tel.set_provider_status("travelpayouts", "ok")
    tel.mark_failed("KeyError: 'routes'")
    doc = finalize(tel)
    assert doc["health"]["status"] == "ERROR" and doc["health"]["reasons"] == ["Run failed: KeyError: 'routes'"]
    assert "run failed: KeyError: 'routes'" in doc["current"]["notes"]


def test_provider_status_derived_when_not_set(settings: Settings) -> None:
    tel = recorder(settings)
    assert tel.provider_status("travelpayouts") == "skipped"
    requests(tel, 3, 1)
    assert tel.provider_status("travelpayouts") == "degraded"
    tel2 = recorder(settings)
    requests(tel2, 0, 2)
    assert tel2.provider_status("travelpayouts") == "error"


def test_airport_health_uses_the_same_thresholds(settings: Settings) -> None:
    tel = recorder(settings)
    requests(tel, 20, origin="JFK", latency=200)
    requests(tel, 17, 3, origin="EWR")
    requests(tel, 4, 6, origin="PHL")
    tel.set_provider_status("travelpayouts", "degraded")
    airports = finalize(tel)["airports"]
    assert list(airports) == list(ORIGINS)
    assert airports["JFK"] == {
        "status": "HEALTHY", "routes_tracked": 336, "routes_with_fares": 250, "routes_verified": 0,
        "requests": 20, "errors": 0, "avg_latency_ms": 200, "p95_latency_ms": 200,
    }
    assert airports["EWR"]["status"] == "DEGRADED" and airports["PHL"]["status"] == "ERROR"
    assert airports["IAD"]["status"] == "HEALTHY" and airports["IAD"]["requests"] == 0


# ---- document shape ----------------------------------------------------------------------------------
TELEMETRY_KEYS = {"schema_version", "mode", "generated_at", "health", "schedule", "current", "runs", "providers",
                  "airports", "coverage", "baseline_maturity_pct"}
RUN_KEYS = {"run_id", "started_at", "finished_at", "duration_s", "mode", "status", "reasons", "requests", "success_pct",
            "latency_ms", "by_provider", "by_origin", "stages", "fares_found", "routes_updated", "deals_found",
            "alerts_sent", "coverage", "baseline_maturity_pct", "notes"}


def test_document_shape_matches_contract(settings: Settings) -> None:
    tel = recorder(settings)
    requests(tel, 5, origin="JFK")
    tel.record_request(provider="serpapi", endpoint="google_travel_explore", origin="EWR", status_code=200,
                       latency_ms=2300, ok=True)
    tel.set_provider_status("travelpayouts", "ok")
    tel.set_provider_status("serpapi", "ok")
    tel.add_stage("bulk", requests=12, fares=900)
    tel.add_stage("bulk", requests=0, fares=100)  # ints accumulate
    tel.add_stage("gapfill", requests=360, budget_exhausted=True)
    tel.add_stage("gapfill", budget_exhausted=False)  # bools overwrite
    tel.add_origin_fares("JFK", 4)
    tel.consume_serpapi(STARTED, 1)
    tel.serpapi_next_origin_index = 7
    doc = finalize(tel)

    assert set(doc) == TELEMETRY_KEYS and doc["schema_version"] == 1 and doc["mode"] == "live"
    assert doc["generated_at"] == "2026-11-29T18:03:48Z"
    assert doc["schedule"] == {"cron": "17 * * * *", "cadence_hours": 1, "last_run_at": "2026-11-29T18:00:07Z",
                               "next_run_at": "2026-11-29T18:17:00Z"}
    run = doc["current"]
    assert set(run) == RUN_KEYS and doc["runs"] == [run]
    assert (run["run_id"], run["started_at"], run["finished_at"], run["duration_s"]) == (
        "2026-11-29T18:00:07Z", "2026-11-29T18:00:07Z", "2026-11-29T18:03:48Z", 221.0)
    assert run["stages"] == {
        "bulk": {"requests": 12, "fares": 1000},
        "gapfill": {"requests": 360, "routes_checked": 0, "routes_found": 0, "routes_pending": 0, "budget_exhausted": False},
        "serpapi": {"requests": 0, "fares": 0},
    }
    assert list(run["by_origin"]) == list(ORIGINS)
    assert run["by_origin"]["JFK"]["fares_found"] == 4 and run["by_origin"]["JFK"]["requests"]["total"] == 5
    assert run["by_origin"]["EWR"]["latency_ms"]["max"] == 2300
    assert set(run["by_provider"]) == {"travelpayouts", "serpapi"}
    assert (run["fares_found"], run["routes_updated"], run["deals_found"], run["alerts_sent"]) == (10, 8, 2, 1)
    assert run["coverage"] == COVERAGE and doc["coverage"] == COVERAGE
    assert run["baseline_maturity_pct"] == 12.3 == doc["baseline_maturity_pct"]
    tp = doc["providers"]["travelpayouts"]
    assert set(tp) == {"status", "last_ok_at", "last_error", "requests", "latency_ms"}
    assert tp["last_ok_at"] == "2026-11-29T18:03:48Z" and tp["last_error"] is None
    quota = doc["providers"]["serpapi"]["quota"]
    assert quota == {"month": "2026-11", "used_this_month": 1, "monthly_cap": 180, "provider_monthly_limit": 250,
                     "day": "2026-11-29", "used_today": 1, "daily_cap": 6, "next_origin_index": 1}
    json.dumps(doc, allow_nan=False)  # strictly serializable


def test_validates_against_shared_schema_when_present(settings: Settings) -> None:
    schema_path = SCHEMAS_DIR / "telemetry.schema.json"
    if not schema_path.exists():
        pytest.skip("schemas/telemetry.schema.json not written yet (Agent 2)")
    jsonschema = pytest.importorskip("jsonschema")
    tel = recorder(settings)
    requests(tel, 3)
    tel.set_provider_status("travelpayouts", "ok")
    jsonschema.validate(finalize(tel), json.loads(schema_path.read_text(encoding="utf-8")))


def test_dry_run_reports_live_mode(settings: Settings) -> None:
    tel = recorder(settings, mode="dry_run")
    assert tel.bundle_mode == "live"
    doc = finalize(tel)
    assert doc["mode"] == "live" and doc["current"]["mode"] == "dry_run"


# ---- history -------------------------------------------------------------------------------------------
def test_runs_capped_at_sixty(settings: Settings) -> None:
    assert settings.telemetry.max_runs == 60
    prev: dict | None = None
    start = STARTED - timedelta(hours=6 * 64)
    for i in range(65):
        t = start + timedelta(hours=6 * i)
        tel = recorder(settings, previous=prev, started=t)
        requests(tel, 1)
        tel.set_provider_status("travelpayouts", "ok")
        prev = finalize(tel, t + timedelta(minutes=3))
    assert prev is not None and len(prev["runs"]) == 60
    ids = [r["run_id"] for r in prev["runs"]]
    assert ids == sorted(ids) and prev["current"] == prev["runs"][-1]
    assert ids[0] == (start + timedelta(hours=6 * 5)).strftime("%Y-%m-%dT%H:%M:%SZ")  # oldest five dropped
    assert len(json.dumps(prev).encode()) < 250_000  # §9 size budget


def test_rerun_with_same_start_replaces_the_run(settings: Settings) -> None:
    first = finalize(recorder(settings))
    second = finalize(recorder(settings, previous=first))
    assert len(second["runs"]) == 1


def test_previous_doc_of_another_mode_is_ignored(settings: Settings) -> None:
    demo_doc = finalize(recorder(settings, mode="demo"))
    demo_doc["providers"]["serpapi"]["quota"]["used_today"] = 6
    tel = recorder(settings, previous=demo_doc, mode="live")
    doc = finalize(tel)
    assert doc["runs"] == [doc["current"]]  # nothing carried over
    assert doc["providers"]["serpapi"]["quota"]["used_today"] == 0
    assert any("demo-pollution guard" in n for n in doc["current"]["notes"])


def test_last_ok_and_last_error_carry_over_when_idle(settings: Settings) -> None:
    tel = recorder(settings)
    tel.record_request(provider="serpapi", endpoint="google_travel_explore", origin="JFK", status_code=500,
                       latency_ms=900, ok=False, error="HTTP 500")
    tel.record_request(provider="serpapi", endpoint="google_travel_explore", origin="EWR", status_code=200,
                       latency_ms=800, ok=True)
    tel.set_provider_status("serpapi", "degraded")
    first = finalize(tel)
    assert first["providers"]["serpapi"]["last_error"] == "google_travel_explore: HTTP 500"
    later = STARTED + timedelta(hours=6)
    idle = recorder(settings, previous=first, started=later)
    idle.set_provider_status("serpapi", "quota_exhausted")
    second = finalize(idle, later + timedelta(minutes=2))
    sp = second["providers"]["serpapi"]
    assert sp["status"] == "quota_exhausted"
    assert sp["last_ok_at"] == first["providers"]["serpapi"]["last_ok_at"]
    assert sp["last_error"] == "google_travel_explore: HTTP 500"


def test_notes_are_deduplicated_and_bounded(settings: Settings) -> None:
    tel = recorder(settings)
    for i in range(100):
        tel.note("same note")
        tel.note(f"note {i} " + "x" * 500)
    notes = finalize(tel)["current"]["notes"]
    assert notes.count("same note") == 1 and len(notes) <= 40 and all(len(n) <= 300 for n in notes)


# ---- persistence -----------------------------------------------------------------------------------------
def test_save_and_load_roundtrip(settings: Settings, tmp_path: Path) -> None:
    doc = finalize(recorder(settings))
    path = tmp_path / "telemetry.json"
    assert save_telemetry(path, doc) is True
    assert save_telemetry(path, doc) is False  # write-only-if-changed
    assert load_telemetry(path) == doc
    text = path.read_text(encoding="utf-8")
    assert text.endswith("\n") and '"runs":[\n' in text  # one run per line


def test_load_tolerates_missing_and_corrupt_files(tmp_path: Path) -> None:
    assert load_telemetry(tmp_path / "nope.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("{oops")
    assert load_telemetry(bad) is None
    old = tmp_path / "old.json"
    old.write_text(json.dumps({"schema_version": 0}))
    assert load_telemetry(old) is None


def test_save_refuses_demo_doc_in_live_dir(settings: Settings) -> None:
    doc = finalize(recorder(settings, mode="mock"))
    with pytest.raises(ValueError, match="live data dir"):
        save_telemetry(DATA_DIR / "telemetry.json", doc)
    assert not (DATA_DIR / "telemetry.json").exists() or json.loads((DATA_DIR / "telemetry.json").read_text())["mode"] == "live"


# ---- schedule metadata ------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("now", "cadence", "minute", "expected"),
    [
        ("2026-11-29T18:00:07Z", 6, 0, "2026-11-30T00:00:00Z"),
        ("2026-11-29T17:59:59Z", 6, 0, "2026-11-29T18:00:00Z"),
        ("2026-11-29T18:00:07Z", 1, 17, "2026-11-29T18:17:00Z"),  # production: 17 * * * *
        ("2026-11-29T18:17:00Z", 1, 17, "2026-11-29T19:17:00Z"),  # strictly after now
        ("2026-11-29T23:30:00Z", 1, 17, "2026-11-30T00:17:00Z"),
        ("2026-11-29T21:00:00Z", 5, 0, "2026-11-30T00:00:00Z"),  # */5 restarts at midnight, like cron
    ],
)
def test_next_cadence_run(now: str, cadence: int, minute: int, expected: str) -> None:
    assert iso_utc(next_cadence_run(parse_iso(now), cadence, minute)) == expected


def test_cron_minute() -> None:
    assert (cron_minute("17 * * * *"), cron_minute("0 */6 * * *"), cron_minute("5 3 * * *")) == (17, 0, 5)
    assert cron_minute("*/30 * * * *") == 0 and cron_minute("") == 0 and cron_minute(None) == 0
