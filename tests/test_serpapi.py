"""SerpApi Google Travel Explore enrichment and its hard quota guard (ARCHITECTURE.md §5.7)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from skywatch.catalog import Catalog, load_catalog
from skywatch.config import Secrets, Settings, load_settings
from skywatch.ingest.pipeline import run_ingestion
from skywatch.ingest.serpapi import diagnostics_note, rotation, trip_nights
from skywatch.models import IngestResult
from skywatch.telemetry import TelemetryRecorder

FIXTURES = Path(__file__).parent / "fixtures" / "ingest"
NOW = datetime(2026, 11, 29, 18, 0, 7, tzinfo=UTC)
KEY = "serp-secret-key-123"
ORIGINS = ["EWR", "JFK", "PHL", "IAD", "BWI", "DCA"]


class VClock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.t += max(0.0, seconds)
        await asyncio.sleep(0)


@pytest.fixture(scope="module")
def catalog() -> Catalog:
    full = load_catalog()
    keep = {"AD", "JP", "IS"}
    return Catalog(full.origins, [n for n in full.nations if n.iso2 in keep], airlines=full.airlines)


def previous_doc(**quota: Any) -> dict[str, Any]:
    base = {
        "month": "2026-11", "used_this_month": 0, "monthly_cap": 180, "provider_monthly_limit": 250,
        "day": "2026-11-29", "used_today": 0, "daily_cap": 6, "next_origin_index": 0,
    }
    base.update(quota)
    return {"schema_version": 1, "mode": "live", "runs": [], "providers": {"serpapi": {"quota": base}}}


class FakeSerp:
    def __init__(self, status: int = 200, payload: dict[str, Any] | None = None, fail_first: int = 0) -> None:
        self.status = status
        self.payload = payload if payload is not None else json.loads((FIXTURES / "serpapi_explore.json").read_text())
        self.fail_first = fail_first
        self.calls: list[dict[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "serpapi.com" and request.url.path == "/search.json"
        self.calls.append(dict(request.url.params))
        if len(self.calls) <= self.fail_first:
            return httpx.Response(500, json={"error": "upstream"})
        if self.status != 200:
            return httpx.Response(self.status, json={"error": "Invalid API key. Your API key should be here: https://serpapi.com/manage-api-key"})
        return httpx.Response(200, json=self.payload)


def enrich(
    catalog: Catalog,
    fake: FakeSerp,
    tmp_path: Path,
    *,
    previous: dict[str, Any] | None = None,
    settings: Settings | None = None,
    secrets: Secrets = Secrets(serpapi_key=KEY),
    allow: bool = True,
    now: datetime = NOW,
) -> tuple[IngestResult, TelemetryRecorder]:
    settings = settings or load_settings()
    tel = TelemetryRecorder(settings, previous=previous, started_at=now, mode="live")
    clock = VClock()
    result = asyncio.run(
        run_ingestion(settings, secrets, catalog, data_dir=tmp_path, telemetry=tel, now=now,
                      transport=httpx.MockTransport(fake), allow_serpapi=allow, sleep=clock.sleep, clock=clock)
    )
    return result, tel


def finalize(tel: TelemetryRecorder, now: datetime = NOW) -> dict[str, Any]:
    return tel.finalize(finished_at=now, fares_found=0, routes_updated=0, deals_found=0, alerts_sent=0,
                        coverage={}, baseline_maturity_pct=0.0, airport_routes={})


# ---- quota guard ---------------------------------------------------------------------------------
def test_allowance_is_min_of_per_run_daily_and_monthly() -> None:
    s = load_settings()
    assert (s.serpapi.origins_per_run, s.serpapi.daily_cap, s.serpapi.monthly_cap, s.serpapi.provider_monthly_limit) == (2, 6, 180, 250)

    def allowance(**quota: Any) -> int:
        return TelemetryRecorder(s, previous=previous_doc(**quota), started_at=NOW, mode="live").serpapi_allowance(NOW)

    assert allowance() == 2
    assert allowance(used_today=4) == 2
    assert allowance(used_today=5) == 1
    assert allowance(used_today=6) == 0
    assert allowance(used_today=9) == 0  # never negative
    assert allowance(used_this_month=179) == 1
    assert allowance(used_this_month=180) == 0


def test_monthly_cap_never_exceeds_the_provider_limit() -> None:
    s = load_settings(overrides={"serpapi": {"monthly_cap": 400, "daily_cap": 50}})
    tel = TelemetryRecorder(s, previous=previous_doc(used_this_month=249), started_at=NOW, mode="live")
    assert tel.serpapi_allowance(NOW) == 1


def test_counters_roll_over_at_utc_day_and_month() -> None:
    s = load_settings()
    prev = previous_doc(day="2026-11-28", used_today=6, used_this_month=40)
    tel = TelemetryRecorder(s, previous=prev, started_at=NOW, mode="live")
    late_yesterday_ny = datetime(2026, 11, 29, 3, 0, tzinfo=UTC)  # 22:00 on the 28th in New York, already the 29th UTC
    assert tel.serpapi_allowance(late_yesterday_ny) == 2
    q = tel.serpapi_quota()
    assert (q["day"], q["used_today"], q["used_this_month"]) == ("2026-11-29", 0, 40)

    prev = previous_doc(month="2026-10", day="2026-10-31", used_today=6, used_this_month=180)
    tel = TelemetryRecorder(s, previous=prev, started_at=NOW, mode="live")
    assert tel.serpapi_allowance(datetime(2026, 11, 1, 0, 0, 1, tzinfo=UTC)) == 2
    tel.consume_serpapi(datetime(2026, 11, 1, 0, 0, 1, tzinfo=UTC), 2)
    q = tel.serpapi_quota()
    assert (q["month"], q["used_this_month"], q["day"], q["used_today"]) == ("2026-11", 2, "2026-11-01", 2)


def test_rotation_wraps_around() -> None:
    assert rotation(ORIGINS, 0, 2) == ["EWR", "JFK"]
    assert rotation(ORIGINS, 5, 2) == ["DCA", "EWR"]
    assert rotation(ORIGINS, 4, 1) == ["BWI"]
    assert rotation(ORIGINS, 2, 0) == [] and rotation([], 0, 2) == []
    assert rotation(ORIGINS, 0, 9) == ORIGINS


# ---- pipeline behaviour ---------------------------------------------------------------------------
def test_calls_rotating_origins_and_merges_fares(catalog: Catalog, tmp_path: Path) -> None:
    fake = FakeSerp()
    result, tel = enrich(catalog, fake, tmp_path, previous=previous_doc(next_origin_index=5, used_today=1, used_this_month=10))
    assert [c["departure_id"] for c in fake.calls] == ["DCA", "EWR"]
    for c in fake.calls:
        assert {k: c[k] for k in ("engine", "type", "travel_duration", "month", "currency", "gl", "hl")} == {
            "engine": "google_travel_explore", "type": "1", "travel_duration": "2", "month": "0",
            "currency": "USD", "gl": "us", "hl": "en",
        }
        assert c["api_key"] == KEY
    assert result.provider_status == {"travelpayouts": "not_configured", "serpapi": "ok"}
    assert {(f.origin, f.city, f.source) for f in result.fares} == {
        ("DCA", "BCN", "serpapi_explore"), ("DCA", "TYO", "serpapi_explore"),
        ("EWR", "BCN", "serpapi_explore"), ("EWR", "TYO", "serpapi_explore"),
    }
    doc = finalize(tel)
    quota = doc["providers"]["serpapi"]["quota"]
    assert (quota["used_today"], quota["used_this_month"], quota["next_origin_index"]) == (3, 12, 1)
    assert doc["current"]["stages"]["serpapi"] == {"requests": 2, "fares": 4}
    # Why rows were dropped, so a run that keeps nothing explains itself on the telemetry page.
    assert "SerpApi DCA+EWR: 8 destinations, 4 kept. dropped: duration 2; unmonitored 2 (United States 2). "\
           "trip nights: 2n x2, 3n x4, 4n x2" in doc["current"]["notes"]
    assert doc["providers"]["serpapi"]["status"] == "ok"
    assert KEY not in json.dumps(doc)  # the key never reaches telemetry


def test_daily_cap_limits_calls_then_exhausts(catalog: Catalog, tmp_path: Path) -> None:
    fake = FakeSerp()
    result, tel = enrich(catalog, fake, tmp_path, previous=previous_doc(used_today=5))
    assert len(fake.calls) == 1 and result.provider_status["serpapi"] == "ok"

    fake2 = FakeSerp()
    result2, tel2 = enrich(catalog, fake2, tmp_path, previous=finalize(tel))
    assert fake2.calls == [] and result2.provider_status["serpapi"] == "quota_exhausted"
    doc = finalize(tel2)
    assert doc["providers"]["serpapi"]["status"] == "quota_exhausted"
    assert doc["health"]["status"] == "ERROR"  # only because Travelpayouts is not configured here
    assert not any("SerpApi" in r for r in doc["health"]["reasons"])  # exhaustion is not an error


def test_quota_persists_across_runs_and_days(catalog: Catalog, tmp_path: Path) -> None:
    prev: dict[str, Any] | None = previous_doc()
    calls = 0
    for hour in (0, 6, 12, 18):  # four runs on one UTC day: 2 + 2 + 2 + 0 = daily cap 6
        fake = FakeSerp()
        when = datetime(2026, 11, 29, hour, 0, 5, tzinfo=UTC)
        _, tel = enrich(catalog, fake, tmp_path, previous=prev, now=when)
        calls += len(fake.calls)
        prev = finalize(tel, when)
    assert calls == 6
    assert prev is not None and prev["providers"]["serpapi"]["quota"]["used_today"] == 6
    fake = FakeSerp()
    next_day = datetime(2026, 11, 30, 0, 0, 5, tzinfo=UTC)
    enrich(catalog, fake, tmp_path, previous=prev, now=next_day)
    assert len(fake.calls) == 2
    assert [c["departure_id"] for c in fake.calls] == ["EWR", "JFK"]  # 3 runs x 2 covered all 6 origins once


def test_not_configured_makes_no_calls(catalog: Catalog, tmp_path: Path) -> None:
    fake = FakeSerp()
    result, tel = enrich(catalog, fake, tmp_path, secrets=Secrets())
    assert fake.calls == [] and result.provider_status["serpapi"] == "not_configured"
    assert finalize(tel)["providers"]["serpapi"]["quota"]["used_today"] == 0


def test_disabled_in_settings(catalog: Catalog, tmp_path: Path) -> None:
    fake = FakeSerp()
    s = load_settings(overrides={"serpapi": {"enabled": False}})
    result, _ = enrich(catalog, fake, tmp_path, settings=s)
    assert fake.calls == [] and result.provider_status["serpapi"] == "disabled"


def test_never_called_on_dry_run(catalog: Catalog, tmp_path: Path) -> None:
    fake = FakeSerp()
    result, tel = enrich(catalog, fake, tmp_path, allow=False)
    assert fake.calls == [] and result.provider_status["serpapi"] == "skipped"
    assert finalize(tel)["providers"]["serpapi"]["quota"]["used_today"] == 0


def test_auth_error_degrades_and_stops(catalog: Catalog, tmp_path: Path) -> None:
    fake = FakeSerp(status=401)
    tp_ok = Secrets(serpapi_key=KEY)
    result, tel = enrich(catalog, fake, tmp_path, secrets=tp_ok)
    assert len(fake.calls) == 1 and result.provider_status["serpapi"] == "error"
    doc = finalize(tel)
    assert doc["providers"]["serpapi"]["status"] == "error"
    assert doc["providers"]["serpapi"]["last_error"].startswith("auth")
    assert any(r.startswith("SerpApi error") for r in doc["health"]["reasons"])
    assert KEY not in json.dumps(doc)


def test_empty_result_is_a_success(catalog: Catalog, tmp_path: Path) -> None:
    fake = FakeSerp(payload={"search_metadata": {"status": "Success"}, "error": "Google hasn't returned any results for this query."})
    result, tel = enrich(catalog, fake, tmp_path)
    assert len(fake.calls) == 2 and result.provider_status["serpapi"] == "ok" and result.fares == []


def test_retries_are_counted_against_the_quota(catalog: Catalog, tmp_path: Path) -> None:
    fake = FakeSerp(fail_first=1)
    result, tel = enrich(catalog, fake, tmp_path)
    assert len(fake.calls) == 3  # 500 + retry for the first origin, 1 call for the second
    assert tel.serpapi_quota()["used_today"] == 3 and result.provider_status["serpapi"] == "ok"


def test_serpapi_fares_lose_ties_to_travelpayouts(catalog: Catalog, tmp_path: Path) -> None:
    serp_rows = json.loads((FIXTURES / "serpapi_explore.json").read_text())
    tp_row = {
        "origin": "NYC", "destination": "BCN", "origin_airport": "EWR", "destination_airport": "BCN", "price": 498,
        "airline": "TP", "departure_at": "2027-01-15T19:00:00-05:00", "return_at": "2027-01-18T10:00:00+01:00",
        "transfers": 1, "return_transfers": 1, "duration_to": 600, "link": "/search/EWR1501BCN18011",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "serpapi.com":
            return httpx.Response(200, json=serp_rows)
        params = dict(request.url.params)
        data = [tp_row] if params.get("origin") == "EWR" and "destination" not in params and request.url.path.endswith("prices_for_dates") else []
        return httpx.Response(200, json={"success": True, "currency": "usd", "data": data})

    s = load_settings(overrides={"travelpayouts": {"gapfill": {"enabled": False}}})
    tel = TelemetryRecorder(s, previous=None, started_at=NOW, mode="live")
    clock = VClock()
    result = asyncio.run(run_ingestion(s, Secrets(travelpayouts_token="t", serpapi_key=KEY), catalog, data_dir=tmp_path,
                                       telemetry=tel, now=NOW, transport=httpx.MockTransport(handler),
                                       sleep=clock.sleep, clock=clock))
    ewr_bcn = [f for f in result.fares if f.key == "EWR-BCN"]
    assert len(ewr_bcn) == 1 and ewr_bcn[0].source == "travelpayouts_dates"  # same price and dates: TP wins
    assert any(f.key == "EWR-TYO" and f.source == "serpapi_explore" for f in result.fares)  # new fares still merge


def test_trip_nights_and_diagnostics_note() -> None:
    assert trip_nights({"start_date": "2027-04-10", "end_date": "2027-04-17"}) == 7
    assert trip_nights({"start_date": "2027-04-10"}) is None and trip_nights({}) is None
    note = diagnostics_note(["PHL", "IAD"], 3, 0, {"unmonitored": 3}, {"United States": 2, "Canada": 1}, {7: 3})
    assert note == "SerpApi PHL+IAD: 3 destinations, 0 kept. dropped: unmonitored 3 (United States 2, Canada 1). trip nights: 7n x3"
    assert diagnostics_note(["PHL"], 0, 0, {}, {}, {}) == "SerpApi PHL: 0 destinations, 0 kept"

