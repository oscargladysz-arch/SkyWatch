"""Web bundles (ARCHITECTURE.md §9): completeness, §7.6 aggregations, sparklines, determinism, orphans, budgets."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from skywatch.catalog import load_catalog
from skywatch.colors import score_color
from skywatch.config import Secrets
from skywatch.engine import (
    EngineResult,
    ScoredRoute,
    baseline_maturity_pct,
    compute_airport_routes,
    compute_coverage,
    process_run,
)
from skywatch.export import NATION_BUDGET_BYTES, SUMMARY_BUDGET_BYTES, export_bundles, sparkline
from skywatch.models import IngestResult, route_key
from skywatch.paths import NATIONS_MASTER_PATH, TARGETS_PATH, web_paths
from tests.fixtures.engine.factory import (
    SCENARIO_START,
    make_fare,
    make_scored,
    make_settings,
    no_data_route,
    small_catalog,
    small_scenario,
    synthetic_result,
    telemetry_doc_fixture,
)

START = SCENARIO_START
SETTINGS = make_settings()
CATALOG = small_catalog()
TELEMETRY = telemetry_doc_fixture()

ROUTE_DETAIL_KEYS = {
    "drop_pct", "deal_score", "tier", "color", "provisional_value_score", "provisional_color",
    "key", "origin", "city", "status", "fare", "baseline", "sample_days", "required_days", "is_best", "sparkline",
}
FARE_VIEW_KEYS = {
    "price_usd", "depart_date", "return_date", "nights", "window", "weekday_match", "airline", "airline_name", "stops",
    "duration_minutes", "dest_airport", "source", "found_at", "observed_at", "google_flights_link", "aviasales_link",
}


def at(days: float = 0, hours: float = 0) -> datetime:
    return START + timedelta(days=days, hours=hours)


def export(tmp_path: Path, result: EngineResult, now: datetime = at(7, 0.1), catalog=CATALOG, mode="live"):
    out = tmp_path / "web"
    return out, export_bundles(SETTINGS, catalog, result, TELEMETRY, out_dir=out, mode=mode, now=now)


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def bundles(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("export")
    result = small_scenario(tmp / "data")
    out, counts = export(tmp, result)
    nations = {p.stem: load(p) for p in sorted((out / "nations").glob("*.json"))}
    return {"result": result, "out": out, "counts": counts, "summary": load(out / "summary.json"), "nations": nations}


# --------------------------------------------------------------------------- completeness


def test_writes_every_bundle(bundles):
    assert bundles["counts"] == {"files_written": 8, "files_unchanged": 0, "files_removed": 0}
    assert sorted(bundles["nations"]) == ["BR", "ES", "FR", "JP", "KP", "MC"]
    assert (bundles["out"] / "telemetry.json").exists()


def test_second_export_is_write_only_if_changed(bundles, tmp_path):
    out, first = export(tmp_path, bundles["result"])
    assert first["files_written"] == 8
    _, again = export(tmp_path, bundles["result"])
    assert again == {"files_written": 0, "files_unchanged": 8, "files_removed": 0}


def test_every_city_has_exactly_six_routes_in_origin_order(bundles):
    for iso2, bundle in bundles["nations"].items():
        nation = CATALOG.nation(iso2)
        assert [c["code"] for c in bundle["cities"]] == [c.code for c in nation.cities]
        for city in bundle["cities"]:
            assert [r["origin"] for r in city["routes"]] == list(SETTINGS.origins)
            assert [r["key"] for r in city["routes"]] == [route_key(o, city["code"]) for o in SETTINGS.origins]
            for route in city["routes"]:
                assert set(route) == ROUTE_DETAIL_KEYS
                assert route["required_days"] == 7
                if route["fare"] is not None:
                    assert set(route["fare"]) == FARE_VIEW_KEYS


def test_nation_summary_is_identical_in_summary_and_nation_file(bundles):
    summary = bundles["summary"]
    assert [n["iso2"] for n in summary["nations"]] == [n.iso2 for n in CATALOG.nations]
    for n in summary["nations"]:
        assert bundles["nations"][n["iso2"]]["nation"] == n


def test_nation_files_have_no_export_timestamps(bundles, tmp_path):
    out, _ = export(tmp_path, bundles["result"], now=at(7, 1))
    before = {p.name: p.read_text() for p in (out / "nations").glob("*.json")}
    summary_before = (out / "summary.json").read_text()
    assert all("generated_at" not in text for text in before.values())
    counts = export_bundles(SETTINGS, CATALOG, bundles["result"], TELEMETRY, out_dir=out, mode="live", now=at(7, 5))
    assert counts["files_written"] == 1  # only summary.json (generated_at) changed
    assert {p.name: p.read_text() for p in (out / "nations").glob("*.json")} == before
    assert (out / "summary.json").read_text() != summary_before


def test_orphan_nation_files_are_removed(bundles, tmp_path):
    nations_dir = tmp_path / "web" / "nations"
    nations_dir.mkdir(parents=True)
    (nations_dir / "XX.json").write_text("{}")
    (nations_dir / "ZZ.json").write_text("{}")
    (nations_dir / "README.txt").write_text("keep me")
    _, counts = export(tmp_path, bundles["result"])
    assert counts["files_removed"] == 2
    assert sorted(p.name for p in nations_dir.iterdir()) == sorted(
        ["BR.json", "ES.json", "FR.json", "JP.json", "KP.json", "MC.json", "README.txt"]
    )


def test_telemetry_is_written_as_is_one_run_per_line(bundles):
    text = (bundles["out"] / "telemetry.json").read_text()
    assert json.loads(text) == TELEMETRY
    run_lines = [ln for ln in text.splitlines() if ln.startswith('{"alerts_sent"')]
    assert len(run_lines) == len(TELEMETRY["runs"])


# --------------------------------------------------------------------------- content


def test_route_detail_content(bundles):
    es = bundles["nations"]["ES"]
    bcn = next(c for c in es["cities"] if c["code"] == "BCN")
    jfk = next(r for r in bcn["routes"] if r["origin"] == "JFK")
    assert jfk["status"] == "VERIFIED" and jfk["sample_days"] == 7
    assert jfk["drop_pct"] == 30.0 and jfk["tier"] == "STEAL" and jfk["deal_score"] == 87.5 and jfk["color"] == "#1EE37A"
    assert jfk["baseline"] == {"median": 1000.0, "p25": 1000.0, "min": 1000, "max": 1000, "sample_days": 7}
    fare = jfk["fare"]
    assert fare["price_usd"] == 700 and fare["airline"] == "TP" and fare["airline_name"] == "TAP Air Portugal"
    assert fare["stops"] == 0 and fare["dest_airport"] == "BCN" and fare["observed_at"] == "2026-11-08T00:00:00Z"
    assert fare["aviasales_link"] == "https://www.aviasales.com/search/JFK0812BCN12121"
    assert jfk["sparkline"] == {"start": "2026-11-01", "values": [1000] * 7 + [700]}
    assert jfk["is_best"] is True
    phl = next(r for r in bcn["routes"] if r["origin"] == "PHL")
    assert phl["status"] == "NO_DATA" and phl["fare"] is None and phl["baseline"] is None and phl["sparkline"] is None
    assert phl["provisional_value_score"] is None and phl["is_best"] is False


def test_warming_and_flex_routes(bundles):
    jp = bundles["nations"]["JP"]["cities"][0]
    tyo = next(r for r in jp["routes"] if r["origin"] == "JFK")
    assert tyo["status"] == "WARMING_UP" and tyo["sample_days"] == 0 and tyo["baseline"] is None
    assert tyo["drop_pct"] is tyo["deal_score"] is tyo["tier"] is tyo["color"] is None
    assert tyo["provisional_value_score"] is not None
    assert tyo["provisional_color"] == score_color(tyo["provisional_value_score"])
    mad = next(c for c in bundles["nations"]["ES"]["cities"] if c["code"] == "MAD")
    phl = next(r for r in mad["routes"] if r["origin"] == "PHL")
    assert phl["fare"]["window"] == "flex" and phl["fare"]["nights"] == 7 and phl["status"] == "WARMING_UP"


def test_city_and_nation_aggregates(bundles):
    es = bundles["nations"]["ES"]
    nation = es["nation"]
    assert nation["coverage"] == "LIVE" and nation["city_count"] == 2 and nation["cities"] == ["MAD", "BCN"]
    assert (nation["routes_total"], nation["routes_with_fares"], nation["routes_verified"]) == (12, 3, 2)
    assert nation["best_deal"]["key"] == "JFK-BCN" and nation["best_origin"] == "JFK"
    assert nation["cheapest"]["key"] == "PHL-MAD" and nation["cheapest"]["price_usd"] == 650
    assert nation["warmup_days"] == 7
    jp = bundles["nations"]["JP"]["nation"]
    assert jp["coverage"] == "WARMING_UP" and jp["best_deal"] is None and jp["best_origin"] == "JFK"
    kp = bundles["nations"]["KP"]["nation"]
    assert kp["coverage"] == "NO_DATA" and kp["restricted"] is True and kp["restriction_note"]
    assert kp["cheapest"] is kp["best_deal"] is kp["best_origin"] is None and kp["warmup_days"] == 0
    bcn = next(c for c in es["cities"] if c["code"] == "BCN")
    assert bcn["status"] == "VERIFIED" and bcn["best"]["key"] == "JFK-BCN"
    assert bundles["nations"]["BR"]["cities"][0]["status"] == "NO_DATA"


def test_gateway_microstate_bundle(bundles):
    mc = bundles["nations"]["MC"]
    assert mc["nation"]["is_gateway"] is True and "Nice" in mc["nation"]["gateway_note"]
    (nce,) = mc["cities"]
    assert nce["is_gateway"] is True and nce["located_in_iso2"] == "FR" and nce["airports"] == ["NCE"]
    assert mc["nation"]["coverage"] == "LIVE"


def test_globe_points_and_arcs(bundles):
    summary = bundles["summary"]
    globe = summary["globe"]
    assert [p["city"] for p in globe["points"]] == [c.code for c in CATALOG.cities()]
    # PHL-PAR was not re-observed on day 8 but its day-7 fare carries forward (within the 72 h TTL).
    assert bundles["result"].routes["PHL-PAR"].fresh is False
    assert len(globe["arcs"]) == summary["stats"]["routes_with_fares"] == 6
    assert {a["key"] for a in globe["arcs"]} == {"JFK-BCN", "EWR-BCN", "EWR-NCE", "JFK-TYO", "PHL-MAD", "PHL-PAR"}
    best = {p["city"]: (p["best"] or {}).get("key") for p in globe["points"]}
    for arc in globe["arcs"]:
        assert arc["is_city_best"] is (best[arc["city"]] == arc["key"])
    assert sum(a["is_city_best"] for a in globe["arcs"]) == 5  # BCN, NCE, TYO, MAD, PAR
    point = next(p for p in globe["points"] if p["city"] == "FNJ")
    assert point["status"] == "NO_DATA" and point["best"] is None


def test_global_stats(bundles):
    stats = bundles["summary"]["stats"]
    assert stats["nations_total"] == 6 and stats["cities_total"] == 7 and stats["routes_total"] == 42
    assert (stats["routes_with_fares"], stats["routes_verified"], stats["routes_warming"]) == (6, 4, 2)
    assert (stats["nations_live"], stats["nations_warming"], stats["nations_no_data"]) == (3, 1, 2)
    assert stats["nations_gateway"] == 1
    assert stats["baseline_maturity_pct"] == 66.7
    assert stats["deals_count"] == 1  # only JFK-BCN (STEAL); the other verified routes are TYPICAL
    assert stats["alert_grade_count"] == 1
    assert stats["best_deal"]["key"] == "JFK-BCN"
    assert stats["cheapest"]["key"] == "PHL-MAD"


def test_summary_settings_and_origins(bundles):
    summary = bundles["summary"]
    assert summary["schema_version"] == 1 and summary["mode"] == "live" and summary["generated_at"] == "2026-11-08T00:06:00Z"
    assert summary["settings"] == {
        "origins": ["EWR", "JFK", "PHL", "IAD", "BWI", "DCA"], "nights_min": 3, "nights_max": 5, "flex_enabled": True,
        "flex_nights_min": 6, "flex_nights_max": 7, "min_baseline_days": 7, "alert_min_drop_pct": 20, "clamp_pct": 40,
        "cadence_hours": 6, "cron": "0 */6 * * *", "dashboard_url": None,
    }
    assert [o["iata"] for o in summary["origins"]] == list(SETTINGS.origins)
    assert summary["origins"][1] == {
        "iata": "JFK", "name": "John F. Kennedy International Airport", "short_name": "New York JFK",
        "metro": "NYC", "lat": 40.6413, "lon": -73.7781,
    }


def test_mode_is_stamped_on_bundles(bundles, tmp_path):
    out, _ = export(tmp_path, bundles["result"], mode="demo")
    assert load(out / "summary.json")["mode"] == "demo"
    assert load(out / "nations" / "ES.json")["mode"] == "demo"


# --------------------------------------------------------------------------- §7.6 city best


def _city_result(routes: list[ScoredRoute]) -> EngineResult:
    by_key = {r.key: r for r in routes}
    full = {}
    for city in CATALOG.cities():
        for origin in SETTINGS.origins:
            key = route_key(origin, city.code)
            full[key] = by_key.get(key) or no_data_route(key, city.iso2)
    coverage = compute_coverage(SETTINGS, CATALOG, full)
    return EngineResult(
        routes=full, deals=[], alerts_sent=0, alert_channels={"telegram": "disabled", "email": "disabled"},
        coverage=coverage, baseline_maturity_pct=baseline_maturity_pct(coverage), routes_updated=0,
        airport_routes=compute_airport_routes(SETTINGS, full), run_day="2026-11-29",
    )


def _bcn_best(tmp_path: Path, routes: list[ScoredRoute]) -> tuple[str | None, list[str]]:
    out, _ = export(tmp_path, _city_result(routes), now=datetime(2026, 11, 29, tzinfo=UTC))
    bcn = next(c for c in load(out / "nations" / "ES.json")["cities"] if c["code"] == "BCN")
    return (bcn["best"] or {}).get("key"), [r["key"] for r in bcn["routes"] if r["is_best"]]


def test_city_best_prefers_verified_max_deal_score_over_cheaper_warming(tmp_path):
    routes = [
        make_scored("JFK-BCN", 900, median=1000.0),  # +10 %
        make_scored("EWR-BCN", 400, status="WARMING_UP", median=None),  # cheapest, not verified
        make_scored("PHL-BCN", 950, median=1200.0),  # +20.8 % -> best deal
    ]
    assert _bcn_best(tmp_path, routes) == ("PHL-BCN", ["PHL-BCN"])


def test_city_best_ties_go_to_canonical_origin_order(tmp_path):
    routes = [make_scored("DCA-BCN", 800), make_scored("JFK-BCN", 800), make_scored("BWI-BCN", 800)]
    assert _bcn_best(tmp_path / "a", routes)[0] == "JFK-BCN"  # EWR JFK PHL IAD BWI DCA
    warming = [make_scored(k, 500, status="WARMING_UP", median=None) for k in ("IAD-BCN", "PHL-BCN")]
    assert _bcn_best(tmp_path / "b", warming)[0] == "PHL-BCN"  # cheapest, tie -> PHL before IAD


def test_city_without_fares_has_no_best(tmp_path):
    assert _bcn_best(tmp_path, []) == (None, [])


# --------------------------------------------------------------------------- sparkline


def test_sparkline_trims_leading_nulls_and_ends_on_run_day():
    series = {"2026-11-20": 500, "2026-11-22": 480, "2026-11-28": 510}
    assert sparkline(series, "2026-11-29", 60) == {
        "start": "2026-11-20",
        "values": [500, None, 480, None, None, None, None, None, 510, None],
    }


def test_sparkline_is_capped_to_sparkline_days():
    run_day = date(2026, 11, 29)
    series = {(run_day - timedelta(days=i)).isoformat(): 400 + i for i in range(100)}
    line = sparkline(series, run_day.isoformat(), 60)
    assert len(line["values"]) == 60 and line["start"] == "2026-10-01" and line["values"][-1] == 400


def test_sparkline_none_when_no_price_in_range():
    assert sparkline({}, "2026-11-29", 60) is None
    assert sparkline({"2026-01-01": 500}, "2026-11-29", 60) is None


# --------------------------------------------------------------------------- real catalog (167 nations)

requires_real_catalog = pytest.mark.skipif(not TARGETS_PATH.exists(), reason="config/targets.json not built yet")


@pytest.fixture(scope="module")
def real_catalog():
    catalog = load_catalog()
    catalog.validate(expected_origins=SETTINGS.origins)
    return catalog


@requires_real_catalog
def test_real_catalog_exports_all_167_nations(real_catalog, tmp_path):
    result = synthetic_result(real_catalog, fill=0.5)
    out = tmp_path / "web"
    counts = export_bundles(SETTINGS, real_catalog, result, TELEMETRY, out_dir=out, mode="live",
                            now=datetime(2026, 11, 29, 6, tzinfo=UTC))
    master = [n["iso2"] for n in load(NATIONS_MASTER_PATH)["nations"]]
    files = sorted(p.stem for p in (out / "nations").glob("*.json"))
    assert len(files) == 167 and sorted(master) == files
    assert counts == {"files_written": 169, "files_unchanged": 0, "files_removed": 0}
    summary = load(out / "summary.json")
    assert [n["iso2"] for n in summary["nations"]] == master
    assert summary["stats"]["nations_total"] == 167 and summary["stats"]["nations_gateway"] == 4
    cities = 0
    for iso2 in master:
        bundle = load(web_paths(out).nation(iso2))
        assert len(bundle["cities"]) >= 1
        for city in bundle["cities"]:
            cities += 1
            assert [r["origin"] for r in city["routes"]] == list(SETTINGS.origins)
    assert cities == len(real_catalog.cities()) == summary["stats"]["cities_total"]
    assert len(summary["globe"]["points"]) == cities


@requires_real_catalog
def test_real_catalog_nation_files_fit_the_budget_at_full_coverage(real_catalog, tmp_path):
    out = tmp_path / "web"
    export_bundles(SETTINGS, real_catalog, synthetic_result(real_catalog, fill=1.0), TELEMETRY, out_dir=out,
                   mode="live", now=datetime(2026, 11, 29, 6, tzinfo=UTC))
    largest = max((p.stat().st_size, p.name) for p in (out / "nations").glob("*.json"))
    assert largest[0] <= NATION_BUDGET_BYTES, largest


@requires_real_catalog
def test_real_catalog_summary_fits_the_budget_at_realistic_coverage(real_catalog, tmp_path):
    # Travelpayouts' cache never covers every exotic route; at <= 55 % of routes priced the summary fits 800 KB.
    # (At 100 % coverage it is ~1.1 MB raw, ~120 KB gzipped: see the size note in the report.)
    out = tmp_path / "web"
    export_bundles(SETTINGS, real_catalog, synthetic_result(real_catalog, fill=0.55), TELEMETRY, out_dir=out,
                   mode="live", now=datetime(2026, 11, 29, 6, tzinfo=UTC))
    assert (out / "summary.json").stat().st_size <= SUMMARY_BUDGET_BYTES


@requires_real_catalog
def test_real_catalog_through_the_engine(real_catalog, tmp_path):
    # Day-1 run on the real registry: every one of the 2016 routes scored, every nation exported.
    fares = [make_fare(o.iata, c.code, 300 + (i * 31) % 900) for i, (_, o, c) in enumerate(real_catalog.iter_routes()) if i % 3 == 0]
    result = process_run(SETTINGS, Secrets(), real_catalog, IngestResult(fares=fares), data_dir=tmp_path / "data",
                         now=datetime(2026, 11, 29, 12, tzinfo=UTC), telemetry=None, send_alerts=False, persist=True,
                         mode="live")
    assert len(result.routes) == len(real_catalog.route_keys()) == 6 * len(real_catalog.cities())
    assert result.coverage["nations_total"] == 167 and result.coverage["gateway_mapped"] == 4
    export_bundles(SETTINGS, real_catalog, result, TELEMETRY, out_dir=tmp_path / "web", mode="live",
                   now=datetime(2026, 11, 29, 12, tzinfo=UTC))
    assert len(list((tmp_path / "web" / "nations").glob("*.json"))) == 167
