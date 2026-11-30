"""Ingestion pipeline (ARCHITECTURE.md §5.1, §5.5, §13): Stage 1, gap-fill, budgets, rotation, state."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from skywatch.catalog import Catalog, load_catalog
from skywatch.config import Secrets, Settings, load_settings
from skywatch.history.statefile import StateModeError
from skywatch.ingest.pipeline import run_ingestion
from skywatch.models import IngestResult, route_key
from skywatch.paths import DATA_DIR, state_paths
from skywatch.telemetry import TelemetryRecorder

NOW = datetime(2026, 11, 29, 18, 0, 7, tzinfo=UTC)
TOKEN = Secrets(travelpayouts_token="tp-test-token")
ORIGINS = ("EWR", "JFK", "PHL", "IAD", "BWI", "DCA")


# ---- helpers -----------------------------------------------------------------------------------
class VClock:
    def __init__(self) -> None:
        self.t = 5000.0

    def __call__(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.t += max(0.0, seconds)
        await asyncio.sleep(0)


@pytest.fixture(scope="module")
def full_catalog() -> Catalog:
    return load_catalog()


@pytest.fixture(scope="module")
def tiny(full_catalog: Catalog) -> Catalog:
    """AR (BUE, COR), IS (REK), MC (NCE gateway): 4 cities x 6 origins = 24 routes, master order."""
    keep = {"AR": 2, "IS": 1, "MC": 1}
    nations = [replace(n, cities=n.cities[: keep[n.iso2]]) for n in full_catalog.nations if n.iso2 in keep]
    return Catalog(full_catalog.origins, nations, airlines=full_catalog.airlines)


def settings_with(**gapfill: Any) -> Settings:
    tp: dict[str, Any] = {"concurrency": gapfill.pop("concurrency", 1)}
    if gapfill:
        tp["gapfill"] = gapfill
    return load_settings(overrides={"travelpayouts": tp})


def row(
    origin_airport: str | None,
    city: str,
    depart: str,
    nights: int,
    price: int,
    *,
    origin: str | None = None,
    dest_airport: str | None = None,
) -> dict[str, Any]:
    d = datetime.fromisoformat(depart)
    ret = (d + timedelta(days=nights)).date().isoformat()
    out: dict[str, Any] = {
        "origin": origin or {"EWR": "NYC", "JFK": "NYC", "PHL": "PHL", "IAD": "WAS", "DCA": "WAS"}.get(origin_airport or "", origin_airport),
        "destination": city,
        "destination_airport": dest_airport or city,
        "price": price,
        "airline": "XX",
        "departure_at": f"{depart}T19:00:00-05:00",
        "return_at": f"{ret}T11:00:00+00:00",
        "transfers": 1,
        "return_transfers": 1,
        "duration_to": 600,
        "link": "/search/x",
    }
    if origin_airport:
        out["origin_airport"] = origin_airport
    return out


@dataclass
class FakeTP:
    """Scriptable Travelpayouts + SerpApi stand-in. Records every request."""

    bulk_dates: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    bulk_latest: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    routes: dict[tuple[str, str], list[dict[str, Any]]] = field(default_factory=dict)
    status: Callable[[str, dict[str, str], int], int] | None = None  # (endpoint, params, n) -> HTTP status
    clock: VClock | None = None
    latency_s: float = 0.0
    calls: list[tuple[str, dict[str, str]]] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        endpoint = request.url.path.rstrip("/").rsplit("/", 1)[-1]
        params = dict(request.url.params)
        self.calls.append((endpoint, params))
        if self.clock is not None:
            self.clock.t += self.latency_s
        assert request.headers.get("X-Access-Token") == TOKEN.travelpayouts_token
        code = self.status(endpoint, params, len(self.calls)) if self.status else 200
        if code != 200:
            return httpx.Response(code, json={"success": False, "data": None, "error": f"HTTP {code}"})
        if endpoint == "prices_for_dates" and "destination" in params:
            rows = self.routes.get((params["origin"], params["destination"]), [])
        elif endpoint == "prices_for_dates":
            rows = self.bulk_dates.get(params["origin"], [])
        else:
            rows = self.bulk_latest.get(params["origin"], [])
        return httpx.Response(200, json={"success": True, "currency": "usd", "data": rows})

    def gapfill_calls(self) -> list[str]:
        return [route_key(p["origin"], p["destination"]) for e, p in self.calls if e == "prices_for_dates" and "destination" in p]

    def bulk_calls(self) -> list[tuple[str, str]]:
        return [(e, p["origin"]) for e, p in self.calls if "destination" not in p]


def ingest(
    settings: Settings,
    catalog: Catalog,
    fake: FakeTP,
    data_dir: Path,
    *,
    secrets: Secrets = TOKEN,
    persist: bool = True,
    now: datetime = NOW,
    mode: str = "live",
    clock: VClock | None = None,
) -> tuple[IngestResult, TelemetryRecorder]:
    clock = clock or fake.clock or VClock()
    tel = TelemetryRecorder(settings, previous=None, started_at=now, mode=mode)  # type: ignore[arg-type]
    result = asyncio.run(
        run_ingestion(
            settings, secrets, catalog, data_dir=data_dir, telemetry=tel, now=now,
            transport=httpx.MockTransport(fake), persist=persist, sleep=clock.sleep, clock=clock,
        )
    )
    return result, tel


def all_routes(catalog: Catalog) -> list[str]:
    return [k for k, _, _ in catalog.iter_routes()]


# ---- Stage 1 + Stage 2 -------------------------------------------------------------------------
def test_stage1_harvest_then_gapfill_only_missing_routes(tiny: Catalog, tmp_path: Path) -> None:
    fake = FakeTP(
        bulk_dates={
            "JFK": [row("JFK", "BUE", "2027-01-14", 4, 700), row("JFK", "REK", "2027-03-04", 4, 389, dest_airport="KEF")],
            "EWR": [row("EWR", "NCE", "2027-02-11", 7, 650)],  # flex only: still gap-filled
        },
        bulk_latest={"IAD": [{"origin": "WAS", "destination": "COR", "depart_date": "2027-01-14", "return_date": "2027-01-18", "value": 980, "trip_class": 0}]},
        routes={("PHL", "BUE"): [row("PHL", "BUE", "2027-01-15", 3, 720)]},
    )
    result, tel = ingest(settings_with(), tiny, fake, tmp_path)

    assert fake.bulk_calls() == [(e, o) for o in ORIGINS for e in ("prices_for_dates", "get_latest_prices")]
    for endpoint, params in fake.calls:
        if "destination" in params:
            assert params["limit"] == "30" and params["market"] == "us" and params["one_way"] == "false"
        elif endpoint == "prices_for_dates":
            assert (params["limit"], params["page"], params["market"], params["currency"]) == ("1000", "1", "us", "usd")
        else:
            assert (params["period_type"], params["trip_class"], params["show_to_affiliates"]) == ("year", "0", "false")

    strict_from_stage1 = {"JFK-BUE", "JFK-REK", "IAD-COR"}
    expected_queue = [k for k in all_routes_by_priority(tiny) if k not in strict_from_stage1]
    assert fake.gapfill_calls() == expected_queue  # concurrency 1: exact priority order
    assert "EWR-NCE" in fake.gapfill_calls()
    assert set(result.route_checks) == set(expected_queue)
    assert result.route_checks["PHL-BUE"] == "found"
    assert result.route_checks["EWR-NCE"] == "empty"

    keys = {f.key: f for f in result.fares}
    assert set(keys) == {"JFK-BUE", "JFK-REK", "EWR-NCE", "IAD-COR", "PHL-BUE"}
    assert keys["IAD-COR"].source == "travelpayouts_latest" and keys["EWR-NCE"].window == "flex"
    assert result.provider_status == {"travelpayouts": "ok", "serpapi": "not_configured"}
    assert result.stats["bulk_requests"] == 12 and result.stats["gapfill_requests"] == len(expected_queue)
    assert result.stats["rows_metro_attributed"] == 1  # the WAS row from the IAD query

    doc = tel.finalize(finished_at=NOW, fares_found=len(result.fares), routes_updated=0, deals_found=0,
                       alerts_sent=0, coverage={}, baseline_maturity_pct=0.0, airport_routes={})
    assert doc["current"]["stages"]["bulk"] == {"requests": 12, "fares": 4}
    assert doc["current"]["stages"]["gapfill"] == {
        "requests": 21, "routes_checked": 21, "routes_found": 1, "routes_pending": 0, "budget_exhausted": False,
    }
    assert doc["current"]["by_origin"]["JFK"]["fares_found"] == 2
    assert doc["health"]["status"] == "HEALTHY"


def all_routes_by_priority(catalog: Catalog) -> list[str]:
    """§5.5 never-checked order: (city rank within nation, nation index, origin index)."""
    ranked = []
    for n_idx, nation in enumerate(catalog.nations):
        for c_idx, city in enumerate(nation.cities):
            for o_idx, origin in enumerate(catalog.origins):
                ranked.append(((c_idx, n_idx, o_idx), route_key(origin.iata, city.code)))
    return [k for _, k in sorted(ranked)]


def test_priority_puts_every_primary_city_first(tiny: Catalog) -> None:
    order = all_routes_by_priority(tiny)
    assert order[:6] == [f"{o}-BUE" for o in ORIGINS]
    assert order[6:12] == [f"{o}-REK" for o in ORIGINS]
    assert order[12:18] == [f"{o}-NCE" for o in ORIGINS]
    assert order[18:] == [f"{o}-COR" for o in ORIGINS]  # secondary cities after all primaries


def test_request_budget_caps_gapfill(tiny: Catalog, tmp_path: Path) -> None:
    fake = FakeTP()
    result, tel = ingest(settings_with(max_requests_per_run=5), tiny, fake, tmp_path)
    assert fake.gapfill_calls() == all_routes_by_priority(tiny)[:5]
    assert result.stats["routes_pending"] == 24 - 5 and result.stats["budget_exhausted"] == 1
    doc = tel.finalize(finished_at=NOW, fares_found=0, routes_updated=0, deals_found=0, alerts_sent=0,
                       coverage={}, baseline_maturity_pct=0.0, airport_routes={})
    assert doc["current"]["stages"]["gapfill"]["budget_exhausted"] is True
    assert any("budget" in n for n in doc["current"]["notes"])


def test_time_budget_caps_gapfill(tiny: Catalog, tmp_path: Path) -> None:
    clock = VClock()
    fake = FakeTP(clock=clock, latency_s=50.0)  # every request takes 50 virtual seconds
    result, _ = ingest(settings_with(time_budget_seconds=240), tiny, fake, tmp_path, clock=clock)
    # Requests start at t=0, 50, 100, 150, 200 (< 240 s) and stop once 250 s have elapsed.
    assert len(fake.gapfill_calls()) == 5
    assert result.stats["budget_exhausted"] == 1 and result.stats["routes_pending"] == 19


def test_parallel_gapfill_respects_request_cap(tiny: Catalog, tmp_path: Path) -> None:
    fake = FakeTP()
    result, _ = ingest(settings_with(max_requests_per_run=7, concurrency=4), tiny, fake, tmp_path)
    assert len(fake.gapfill_calls()) == 7
    assert sorted(fake.gapfill_calls()) == sorted(all_routes_by_priority(tiny)[:7])
    assert len(result.route_checks) == 7


def test_rotation_oldest_checked_first_and_miss_backoff(tiny: Catalog, tmp_path: Path) -> None:
    paths = state_paths(tmp_path)
    paths.scan_state.parent.mkdir(parents=True)

    def at(hours_ago: float) -> str:
        return (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")

    checked = {k: {"last_checked_at": at(30), "last_found_at": at(30), "misses": 0, "last_result": "found"} for k in all_routes(tiny)}
    checked["EWR-COR"] = {"last_checked_at": at(40), "last_found_at": None, "misses": 0, "last_result": "found"}
    checked["JFK-COR"] = {"last_checked_at": at(35), "last_found_at": None, "misses": 0, "last_result": "found"}
    checked["PHL-COR"] = {"last_checked_at": at(2), "last_found_at": None, "misses": 1, "last_result": "empty"}  # 6 h backoff
    checked["IAD-COR"] = {"last_checked_at": at(7), "last_found_at": None, "misses": 1, "last_result": "empty"}  # due
    checked["BWI-COR"] = {"last_checked_at": at(20), "last_found_at": None, "misses": 3, "last_result": "empty"}  # 24 h
    checked["DCA-COR"] = {"last_checked_at": at(71.0), "last_found_at": None, "misses": 9, "last_result": "empty"}  # 72 h cap
    checked["EWR-NCE"] = {"last_checked_at": at(50), "last_found_at": None, "misses": 2, "last_result": "empty"}  # 12 h: due
    del checked["DCA-REK"]  # never checked
    checked["BWI-REK"] = {"last_checked_at": None, "last_found_at": None, "misses": 0, "last_result": "error"}
    paths.scan_state.write_text(
        json.dumps({"schema_version": 1, "mode": "live", "updated_at": at(6), "routes": checked}), encoding="utf-8"
    )

    fake = FakeTP()
    ingest(settings_with(max_requests_per_run=6), tiny, fake, tmp_path, persist=False)
    # never-checked (incl. a route whose only check errored) first, then oldest last_checked_at
    assert fake.gapfill_calls() == ["BWI-REK", "DCA-REK", "EWR-NCE", "EWR-COR", "JFK-COR", "EWR-BUE"]

    uncapped = FakeTP()
    ingest(settings_with(), tiny, uncapped, tmp_path, persist=False)
    queue = uncapped.gapfill_calls()
    assert {"PHL-COR", "BWI-COR", "DCA-COR"}.isdisjoint(queue)  # still in miss-backoff
    assert "IAD-COR" in queue and "EWR-NCE" in queue  # backoff elapsed
    assert len(queue) == 24 - 3
    assert queue[:5] == ["BWI-REK", "DCA-REK", "EWR-NCE", "EWR-COR", "JFK-COR"]
    assert queue[-1] == "IAD-COR"  # checked 7 h ago: the most recent, so the last in line



def test_backoff_routes_are_left_out_entirely(tiny: Catalog, tmp_path: Path) -> None:
    paths = state_paths(tmp_path)
    paths.scan_state.parent.mkdir(parents=True)
    stamp = (NOW - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    routes = {k: {"last_checked_at": stamp, "last_found_at": None, "misses": 1, "last_result": "empty"} for k in all_routes(tiny)}
    paths.scan_state.write_text(json.dumps({"schema_version": 1, "mode": "live", "updated_at": stamp, "routes": routes}))
    fake = FakeTP()
    result, _ = ingest(settings_with(), tiny, fake, tmp_path)
    assert fake.gapfill_calls() == [] and result.route_checks == {}
    assert result.stats["routes_pending"] == 0 and result.stats["budget_exhausted"] == 0


def test_scan_state_records_found_empty_error(tiny: Catalog, tmp_path: Path) -> None:
    def status(endpoint: str, params: dict[str, str], n: int) -> int:
        return 400 if params.get("destination") == "REK" and params["origin"] == "JFK" else 200

    fake = FakeTP(routes={("EWR", "BUE"): [row("EWR", "BUE", "2027-01-14", 4, 700)]}, status=status)
    result, _ = ingest(settings_with(), tiny, fake, tmp_path)
    assert result.route_checks["EWR-BUE"] == "found"
    assert result.route_checks["PHL-BUE"] == "empty"
    assert result.route_checks["JFK-REK"] == "error"

    doc = json.loads(state_paths(tmp_path).scan_state.read_text(encoding="utf-8"))
    assert doc["mode"] == "live" and doc["schema_version"] == 1 and doc["updated_at"] == "2026-11-29T18:00:07Z"
    stamp = "2026-11-29T18:00:07Z"
    assert doc["routes"]["EWR-BUE"] == {"last_checked_at": stamp, "last_found_at": stamp, "last_result": "found", "misses": 0}
    assert doc["routes"]["PHL-BUE"] == {"last_checked_at": stamp, "last_found_at": None, "last_result": "empty", "misses": 1}
    assert doc["routes"]["JFK-REK"] == {"last_checked_at": None, "last_found_at": None, "last_result": "error", "misses": 0}
    text = state_paths(tmp_path).scan_state.read_text(encoding="utf-8")
    assert text.count("\n") >= 24  # one route per line

    # Next run, 7 h later: an empty route returning a fare resets its misses.
    later = NOW + timedelta(hours=7)
    fake2 = FakeTP(routes={("PHL", "BUE"): [row("PHL", "BUE", "2027-01-21", 4, 690)]})
    ingest(settings_with(), tiny, fake2, tmp_path, now=later)
    doc2 = json.loads(state_paths(tmp_path).scan_state.read_text(encoding="utf-8"))
    assert doc2["routes"]["PHL-BUE"]["misses"] == 0 and doc2["routes"]["PHL-BUE"]["last_result"] == "found"
    assert fake2.gapfill_calls()[0] == "JFK-REK"  # the errored route is still "never checked"


def test_no_persist_writes_nothing(tiny: Catalog, tmp_path: Path) -> None:
    ingest(settings_with(), tiny, FakeTP(), tmp_path, persist=False)
    assert not state_paths(tmp_path).scan_state.exists()


def test_state_mode_guard(tiny: Catalog, tmp_path: Path) -> None:
    p = state_paths(tmp_path).scan_state
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"schema_version": 1, "mode": "demo", "updated_at": "x", "routes": {}}))
    with pytest.raises(StateModeError):
        ingest(settings_with(), tiny, FakeTP(), tmp_path)
    with pytest.raises(StateModeError):  # a mock run may never touch the live data dir
        ingest(settings_with(), tiny, FakeTP(), DATA_DIR, mode="mock", persist=False)


def test_corrupt_scan_state_starts_fresh(tiny: Catalog, tmp_path: Path) -> None:
    p = state_paths(tmp_path).scan_state
    p.parent.mkdir(parents=True)
    p.write_text("{not json")
    fake = FakeTP()
    result, _ = ingest(settings_with(), tiny, fake, tmp_path)
    assert len(fake.gapfill_calls()) == 24 and result.provider_status["travelpayouts"] == "ok"


# ---- degradation -------------------------------------------------------------------------------
def test_missing_token_makes_zero_requests(tiny: Catalog, tmp_path: Path) -> None:
    fake = FakeTP()
    result, tel = ingest(settings_with(), tiny, fake, tmp_path, secrets=Secrets())
    assert fake.calls == []
    assert result.fares == [] and result.route_checks == {}
    assert result.provider_status == {"travelpayouts": "not_configured", "serpapi": "not_configured"}
    doc = tel.finalize(finished_at=NOW, fares_found=0, routes_updated=0, deals_found=0, alerts_sent=0,
                       coverage={}, baseline_maturity_pct=0.0, airport_routes={})
    assert doc["health"] == {"status": "ERROR", "reasons": ["TRAVELPAYOUTS_TOKEN not configured"]}
    assert doc["current"]["requests"]["total"] == 0


def test_auth_failure_stops_travelpayouts_and_skips_gapfill(tiny: Catalog, tmp_path: Path) -> None:
    fake = FakeTP(status=lambda e, p, n: 401)
    result, tel = ingest(settings_with(concurrency=4), tiny, fake, tmp_path)
    assert len(fake.calls) == 1  # nothing after the first 401
    assert result.provider_status["travelpayouts"] == "error"
    assert result.route_checks == {} and result.stats["gapfill_skipped_auth"] == 24
    doc = tel.finalize(finished_at=NOW, fares_found=0, routes_updated=0, deals_found=0, alerts_sent=0,
                       coverage={}, baseline_maturity_pct=0.0, airport_routes={})
    assert doc["health"]["status"] == "ERROR"
    assert any(r.startswith("Travelpayouts error: auth") for r in doc["health"]["reasons"])
    assert "Gap-fill skipped 24 routes after an auth failure" in doc["health"]["reasons"]
    assert "skipped_auth" not in doc["current"]["stages"]["gapfill"]  # exported keys stay exact


def test_auth_failure_during_gapfill(tiny: Catalog, tmp_path: Path) -> None:
    fake = FakeTP(status=lambda e, p, n: 403 if "destination" in p and n >= 15 else 200)
    result, _ = ingest(settings_with(), tiny, fake, tmp_path)
    assert len(fake.gapfill_calls()) == 3  # calls 13, 14 ok; call 15 is the 403
    assert result.provider_status["travelpayouts"] == "error"
    assert list(result.route_checks.values()).count("error") == 1  # the 403'd route
    assert result.stats["gapfill_skipped_auth"] == 24 - 3


def test_429_degrades_but_recovers(tiny: Catalog, tmp_path: Path) -> None:
    fake = FakeTP(status=lambda e, p, n: 429 if n in (2, 9) else 200)
    result, tel = ingest(settings_with(), tiny, fake, tmp_path)
    assert result.provider_status["travelpayouts"] == "ok"
    doc = tel.finalize(finished_at=NOW, fares_found=0, routes_updated=0, deals_found=0, alerts_sent=0,
                       coverage={}, baseline_maturity_pct=0.0, airport_routes={})
    assert doc["current"]["requests"]["http_429"] == 2 and doc["current"]["requests"]["errors"] == 0
    assert doc["health"] == {"status": "DEGRADED", "reasons": ["2 HTTP 429 responses"]}


def test_provider_outage_never_raises(tiny: Catalog, tmp_path: Path) -> None:
    fake = FakeTP(status=lambda e, p, n: 503)
    result, tel = ingest(settings_with(), tiny, fake, tmp_path)
    assert result.fares == [] and result.provider_status["travelpayouts"] == "error"
    assert len(fake.calls) == 12 * 5  # circuit breaker opens after 12 failed requests (5 attempts each)
    doc = tel.finalize(finished_at=NOW, fares_found=0, routes_updated=0, deals_found=0, alerts_sent=0,
                       coverage={}, baseline_maturity_pct=0.0, airport_routes={})
    assert doc["health"]["status"] == "ERROR"


def test_unexpected_transport_exception_is_contained(tiny: Catalog, tmp_path: Path) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("transport bug")

    tel = TelemetryRecorder(settings_with(), previous=None, started_at=NOW, mode="live")
    clock = VClock()
    result = asyncio.run(
        run_ingestion(settings_with(), TOKEN, tiny, data_dir=tmp_path, telemetry=tel, now=NOW,
                      transport=httpx.MockTransport(boom), sleep=clock.sleep, clock=clock)
    )
    assert result.provider_status["travelpayouts"] == "error"


def test_dedup_across_stage1_sources(tiny: Catalog, tmp_path: Path) -> None:
    fake = FakeTP(
        bulk_dates={"JFK": [row("JFK", "BUE", "2027-01-14", 4, 700)]},
        bulk_latest={"JFK": [
            {"origin": "NYC", "destination": "BUE", "depart_date": "2027-01-14", "return_date": "2027-01-18", "value": 700},
            {"origin": "NYC", "destination": "BUE", "depart_date": "2027-01-21", "return_date": "2027-01-25", "value": 650},
        ]},
    )
    result, _ = ingest(settings_with(max_requests_per_run=0), tiny, fake, tmp_path)
    jfk = [(f.depart_date, f.price_usd, f.source) for f in result.fares if f.key == "JFK-BUE"]
    assert jfk == [("2027-01-14", 700, "travelpayouts_dates"), ("2027-01-21", 650, "travelpayouts_latest")]


def test_pagination_stops_on_short_page(tiny: Catalog, tmp_path: Path) -> None:
    s = load_settings(overrides={"travelpayouts": {"concurrency": 1, "bulk": {"limit": 2, "max_pages": 3}, "gapfill": {"enabled": False}}})
    rows = [row("JFK", "BUE", f"2027-01-{d:02d}", 4, 700 + d) for d in (7, 14, 21)]
    pages: dict[str, list[dict[str, Any]]] = {"1": rows[:2], "2": rows[2:], "3": []}

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        data = pages[params["page"]] if params["origin"] == "JFK" and request.url.path.endswith("prices_for_dates") else []
        return httpx.Response(200, json={"success": True, "currency": "usd", "data": data})

    calls: list[str] = []

    def recording(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.url.path.rsplit('/', 1)[-1]}:{request.url.params['origin']}:{request.url.params['page']}")
        return handler(request)

    tel = TelemetryRecorder(s, previous=None, started_at=NOW, mode="live")
    clock = VClock()
    result = asyncio.run(run_ingestion(s, TOKEN, tiny, data_dir=tmp_path, telemetry=tel, now=NOW,
                                       transport=httpx.MockTransport(recording), sleep=clock.sleep, clock=clock))
    assert [c for c in calls if c.startswith("prices_for_dates:JFK")] == ["prices_for_dates:JFK:1", "prices_for_dates:JFK:2"]
    assert len([f for f in result.fares if f.key == "JFK-BUE"]) == 3
    assert result.route_checks == {}  # gap-fill disabled


# ---- integration with the shared mock (Agent 4) ----------------------------------------------------
def test_full_catalog_against_shared_mock(full_catalog: Catalog, tmp_path: Path) -> None:
    mock_api = pytest.importorskip("skywatch.demo.mock_api")
    settings = load_settings()
    clock = mock_api.VirtualClock()
    tel = TelemetryRecorder(settings, previous=None, started_at=NOW, mode="mock")
    transport = mock_api.mock_transport(full_catalog, settings, now=NOW, clock=clock)
    secrets = Secrets(travelpayouts_token=mock_api.MOCK_TP_TOKEN, serpapi_key=mock_api.MOCK_SERPAPI_KEY)
    result = asyncio.run(run_ingestion(settings, secrets, full_catalog, data_dir=tmp_path / "mock", telemetry=tel,
                                       now=NOW, transport=transport, sleep=clock.sleep, clock=clock))
    assert result.provider_status == {"travelpayouts": "ok", "serpapi": "ok"}
    assert len(result.fares) > 1000
    assert result.stats["rejected_origin"] > 0  # LaGuardia rows
    assert result.stats["rows_metro_attributed"] > 0
    assert result.stats["gapfill_requests"] <= settings.travelpayouts.gapfill.max_requests_per_run
    assert clock.elapsed < settings.travelpayouts.gapfill.time_budget_seconds + 60
    valid = set(full_catalog.route_keys())
    assert all(f.key in valid for f in result.fares)
    doc = json.loads((tmp_path / "mock" / "state" / "scan_state.json").read_text())
    assert doc["mode"] == "mock"
