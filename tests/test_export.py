"""The web bundles (ARCHITECTURE.md §9): the files of a small run member by member, the rules of §9.4, the calendar
block, and how the files are written."""

from __future__ import annotations

import functools
import json
import logging
import re
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType
from typing import Any, NamedTuple, get_args

import pytest
from jsonschema import Draft202012Validator

from skywatch import export as export_mod
from skywatch.catalog import Catalog, catalog_from_dict, load_catalog
from skywatch.config import Secrets, Settings
from skywatch.engine import EngineResult, ScoredTrip, baseline_maturity_pct, compute_coverage, process_run
from skywatch.export import (
    BundleBuilder, baseline_view, calendar_block, export_bundles, fare_view, option_view, settings_block, sparkline,
    trip_detail, trip_ref,
)
from skywatch.models import Bags, BundleMode, LookupRecord
from skywatch.paths import SCHEMAS_DIR
from skywatch.telemetry import TelemetryRecorder, save_telemetry
from skywatch.trips import CityFacts, trip_universe
from tests.fixtures.core import (
    NOW, RUN_DAY, TODAY, make_ctx, make_offer, make_settings, make_store, make_trip, small_catalog, small_catalog_doc,
)
from tests.fixtures.engine.factory import (
    SCENARIO_RUNS, make_ingest, make_scored, small_scenario, synthetic_result, telemetry_doc_fixture,
)

SETTINGS = make_settings()
CATALOG = small_catalog()
REAL_CATALOG = load_catalog()
CTX = make_ctx(NOW.date())
REK = "REK:long_weekend"
LIM = "LIM:break_8@spring-2027"
NCE = "NCE:break_8@spring-2027"
TYO = "TYO:break_11@spring-2027"
FUN = "FUN:break_11@postgrad-2027"
NICE_NOTE = "Gateway for Monaco: Nice Côte d'Azur Airport, France, about 30 km from Monaco."
NO_TRIPS = {"long_weekend": None, "break_8": None, "break_11": None}
NO_SCORES = {"drop_pct": None, "deal_score": None, "tier": None, "color": None, "provisional_value_score": None,
             "provisional_color": None}

# The four trips of the scenario that have a fare, as TripRef.
REK_REF: dict[str, Any] = {
    "key": REK, "slot": "long_weekend", "trip": "long_weekend", "break_id": None, "label": "Long weekend",
    "city": "REK", "city_name": "Reykjavik", "iso2": "IS", "nation": "Iceland", "status": "VERIFIED",
    "price_usd": 338, "depart_date": "2027-06-03", "return_date": "2027-06-06", "days": 4, "origin": "JFK", "stops": 0,
    "observed_at": "2027-01-20T16:17:12Z", "sample_days": 6,
    "scores": {"drop_pct": 26.2, "deal_score": 82.8, "tier": "GREAT_DEAL", "color": "#34E07D",
               "provisional_value_score": 50.0, "provisional_color": "#FBBF24"},
}
LIM_REF: dict[str, Any] = {
    "key": LIM, "slot": "break_8@spring-2027", "trip": "break_8", "break_id": "spring-2027",
    "label": "Spring break, 8+ days", "city": "LIM", "city_name": "Lima", "iso2": "PE", "nation": "Peru",
    "status": "WARMING_UP", "price_usd": 598, "depart_date": "2027-03-05", "return_date": "2027-03-12", "days": 8,
    "origin": "JFK", "stops": 0, "observed_at": "2027-01-17T23:17:02Z", "sample_days": 2,
    "scores": {**NO_SCORES, "provisional_value_score": 100.0, "provisional_color": "#00E676"},
}
NCE_REF: dict[str, Any] = {
    "key": NCE, "slot": "break_8@spring-2027", "trip": "break_8", "break_id": "spring-2027",
    "label": "Spring break, 8+ days", "city": "NCE", "city_name": "Nice", "iso2": "MC", "nation": "Monaco",
    "status": "VERIFIED", "price_usd": 731, "depart_date": "2027-03-05", "return_date": "2027-03-12", "days": 8,
    "origin": "JFK", "stops": 0, "observed_at": "2027-01-20T16:17:12Z", "sample_days": 3,
    "scores": {"drop_pct": -0.4, "deal_score": 49.5, "tier": "TYPICAL", "color": "#FBBE25",
               "provisional_value_score": 0.0, "provisional_color": "#EF4444"},
}
TYO_REF: dict[str, Any] = {
    "key": TYO, "slot": "break_11@spring-2027", "trip": "break_11", "break_id": "spring-2027",
    "label": "Spring break, 11+ days", "city": "TYO", "city_name": "Tokyo", "iso2": "JP", "nation": "Japan",
    "status": "VERIFIED", "price_usd": 1160, "depart_date": "2027-03-04", "return_date": "2027-03-14", "days": 11,
    "origin": "JFK", "stops": 0, "observed_at": "2027-01-17T23:17:02Z", "sample_days": 4,
    "scores": {"drop_pct": 0.9, "deal_score": 51.1, "tier": "TYPICAL", "color": "#F3C225",
               "provisional_value_score": 50.0, "provisional_color": "#FBBF24"},
}
_PLAIN = {"is_gateway": False, "gateway_note": None, "restricted": False, "restriction_note": None, "city_count": 1}
NATION_ROWS: list[dict[str, Any]] = [
    {**_PLAIN, "iso2": "PE", "name": "Peru", "region": "South America", "continent": "Americas",
     "centroid": {"lat": -9.19, "lon": -75.0152}, "coverage": "WARMING_UP", "cities": ["LIM"], "trips_total": 4,
     "trips_with_fares": 1, "trips_verified": 0, "warmup_days": 2, "cheapest": LIM_REF, "best_deal": None,
     "by_trip": {**NO_TRIPS, "break_8": LIM_REF}},
    {**_PLAIN, "iso2": "TV", "name": "Tuvalu", "region": "Oceania", "continent": "Oceania",
     "centroid": {"lat": -8.5211, "lon": 179.1983}, "coverage": "NO_DATA", "cities": ["FUN"], "trips_total": 2,
     "trips_with_fares": 0, "trips_verified": 0, "warmup_days": 0, "cheapest": None, "best_deal": None,
     "by_trip": NO_TRIPS},
    {**_PLAIN, "iso2": "IS", "name": "Iceland", "region": "Europe", "continent": "Europe",
     "centroid": {"lat": 64.9631, "lon": -19.0208}, "coverage": "LIVE", "cities": ["REK"], "trips_total": 5,
     "trips_with_fares": 1, "trips_verified": 1, "warmup_days": 6, "cheapest": REK_REF, "best_deal": REK_REF,
     "by_trip": {**NO_TRIPS, "long_weekend": REK_REF}},
    {**_PLAIN, "iso2": "MC", "name": "Monaco", "region": "Europe", "continent": "Europe",
     "centroid": {"lat": 43.7384, "lon": 7.4246}, "coverage": "LIVE", "cities": ["NCE"], "trips_total": 4,
     "trips_with_fares": 1, "trips_verified": 1, "warmup_days": 3, "cheapest": NCE_REF, "best_deal": NCE_REF,
     "by_trip": {**NO_TRIPS, "break_8": NCE_REF}, "is_gateway": True,
     "gateway_note": "Monaco has no airport; its nearest commercial gateway is Nice Côte d'Azur (NCE), France, "
                     "about 30 km by road."},
    {**_PLAIN, "iso2": "JP", "name": "Japan", "region": "East Asia", "continent": "Asia",
     "centroid": {"lat": 36.2048, "lon": 138.2529}, "coverage": "LIVE", "cities": ["TYO"], "trips_total": 2,
     "trips_with_fares": 1, "trips_verified": 1, "warmup_days": 4, "cheapest": TYO_REF, "best_deal": TYO_REF,
     "by_trip": {**NO_TRIPS, "break_11": TYO_REF}},
]


class Exported(NamedTuple):
    result: EngineResult
    out: Path
    counts: dict[str, int]

    @property
    def summary(self) -> dict[str, Any]:
        return _read(self.out / "summary.json")

    def nation(self, iso2: str) -> dict[str, Any]:
        return _read(self.out / "nations" / f"{iso2}.json")

    def details(self) -> dict[str, dict[str, Any]]:
        """The TripDetail of every trip by its key, in the order of the summary rows, the cities and their trips."""
        bundles = [self.nation(row["iso2"]) for row in self.summary["nations"]]
        return {trip["key"]: trip for doc in bundles for city in doc["cities"] for trip in city["trips"]}

    def files(self) -> dict[str, bytes]:
        paths = sorted(path for path in self.out.rglob("*") if path.is_file())
        return {path.relative_to(self.out).as_posix(): path.read_bytes() for path in paths}


def _read(path: Path) -> dict[str, Any]:
    doc: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return doc


def _export(
    out: Path, result: EngineResult, *, settings: Settings = SETTINGS, catalog: Catalog = CATALOG,
    mode: BundleMode = "live", now: datetime = NOW, doc: Mapping[str, Any] | None = None,
) -> Exported:
    telemetry = telemetry_doc_fixture() if doc is None else doc
    return Exported(result, out, export_bundles(settings, catalog, result, telemetry, out_dir=out, mode=mode, now=now))


def _result(*trips: ScoredTrip) -> EngineResult:
    """The result of the run of NOW on the small catalog: the given trips, and every other trip without a fare."""
    given = {trip.key: trip for trip in trips}
    keys = [trip.key for trip in trip_universe(CATALOG, CTX)]
    every = {key: given.pop(key, None) or make_scored(key, None, median=None) for key in keys}
    assert not given, f"not in the universe: {sorted(given)}"
    coverage = compute_coverage(CATALOG, every)
    return EngineResult(
        trips=every, deals=[], new_deals=[], alerts_sent=0, alert_channels={}, coverage=coverage,
        baseline_maturity_pct=baseline_maturity_pct(coverage), run_day=RUN_DAY, ctx=CTX,
    )


def _rows(members: str, *rows: tuple[Any, ...]) -> list[dict[str, Any]]:
    """Objects with these members, one per row of values."""
    return [dict(zip(members.split(), row, strict=True)) for row in rows]


@functools.cache
def _validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(_read(SCHEMAS_DIR / f"{name}.schema.json"))


def _assert_valid(exported: Exported) -> None:
    """Every file fits its schema, and only coordinates have more than one decimal."""
    for name, data in exported.files().items():
        schema = "nation" if name.startswith("nations/") else name.removesuffix(".json")
        errors = [f"{list(e.absolute_path)}: {e.message}" for e in _validator(schema).iter_errors(json.loads(data))]
        assert not errors, f"{name}: {errors[:5]}"
        longer = {member for member, _ in re.findall(rb'"(\w+)":-?\d+\.(\d\d+)', data)}
        assert longer <= {b"lat", b"lon"}, name


def _assert_rules(exported: Exported, catalog: Catalog) -> None:
    """What §9.4 says about members of different objects, which no schema can check."""
    summary = exported.summary
    rows = {row["iso2"]: row for row in summary["nations"]}
    points = {point["city"]: point for point in summary["globe"]["points"]}
    arcs = summary["globe"]["arcs"]
    assert list(points) == [city.code for city in catalog.cities()]
    assert len(arcs) == summary["stats"]["trips_with_fares"]
    for nation in catalog.nations:
        bundle = exported.nation(nation.iso2)
        assert bundle["nation"] == rows[nation.iso2]
        for city in bundle["cities"]:
            best = city["best"]
            expected = [] if best is None else [best]
            assert points[city["code"]]["best"] == best
            assert [trip["key"] for trip in city["trips"] if trip["is_best"]] == [ref["key"] for ref in expected]
            best_arcs = [arc for arc in arcs if arc["city"] == city["code"] and arc["is_city_best"]]
            assert [{k: v for k, v in arc.items() if k != "is_city_best"} for arc in best_arcs] == expected
    for key, trip in exported.details().items():
        fare, days = trip["fare"], trip["sample_days"]
        assert days == (0 if trip["baseline"] is None else trip["baseline"]["sample_days"]), key
        if fare is not None:
            assert trip["checked_at"] == fare["observed_at"], key
            assert (trip["status"] == "VERIFIED") == (days >= trip["required_days"]), key
            departures = [fare["depart_date"], *(option["depart_date"] for option in trip["alternatives"])]
            assert len(set(departures)) == len(departures) <= 5, key
            prices = [fare["price_usd"], *(option["price_usd"] for option in trip["alternatives"])]
            assert prices == sorted(prices), key


@pytest.fixture(scope="module")
def scenario(tmp_path_factory: pytest.TempPathFactory) -> Exported:
    """The bundles of the last run of small_scenario: every status, every no-data reason, a nation without fares."""
    root = tmp_path_factory.mktemp("scenario")
    return _export(root / "web", small_scenario(root / "data"))


# ---- the files of the scenario, member by member ---------------------------------------------------------
def test_the_scenario_gives_valid_files(scenario: Exported) -> None:
    assert scenario.counts == {"files_written": 7, "files_unchanged": 0, "files_removed": 0}
    nations = [f"nations/{iso2}.json" for iso2 in ("IS", "JP", "MC", "PE", "TV")]
    assert list(scenario.files()) == [*nations, "summary.json", "telemetry.json"]
    _assert_valid(scenario)
    _assert_rules(scenario, CATALOG)


def test_summary_json(scenario: Exported) -> None:
    summary = scenario.summary
    assert summary.pop("nations") == NATION_ROWS
    calendar, globe, origins = summary.pop("calendar"), summary.pop("globe"), summary.pop("origins")
    assert summary == {
        "schema_version": 2,
        "mode": "live",
        "generated_at": "2027-01-20T16:17:12Z",
        "settings": {
            "origins": ["EWR", "JFK", "PHL", "IAD", "BWI", "DCA"],
            "home_areas": [["EWR", "JFK"], ["PHL"], ["IAD", "BWI", "DCA"]],
            "horizon_days": 365, "first_day_from_hour": 5, "searches_per_scrape": 250, "fare_ttl_hours": 168,
            "min_baseline_days": 3, "alert_min_drop_pct": 20, "clamp_pct": 40, "cadence_hours": 6,
            "cron": "17 * * * *", "dashboard_url": None,
        },
        "home": {"lat": 39.6978, "lon": -75.7267},
        "stats": {
            "nations_total": 5, "cities_total": 5, "trips_total": 17, "trips_with_fares": 4, "trips_verified": 3,
            "trips_warming": 1, "nations_live": 3, "nations_warming": 1, "nations_no_data": 1, "nations_gateway": 1,
            "baseline_maturity_pct": 75.0, "deals_count": 1, "alert_grade_count": 1, "cheapest": REK_REF,
            "best_deal": REK_REF,
        },
    }
    assert [origin["iata"] for origin in origins] == ["EWR", "JFK", "PHL", "IAD", "BWI", "DCA"]
    assert origins[1] == {"iata": "JFK", "name": "John F. Kennedy International Airport", "short_name": "New York JFK",
                          "metro": "NYC", "lat": 40.6413, "lon": -73.7781, "class_day_from_hour": None}
    assert [origin["class_day_from_hour"] for origin in origins] == [None, None, None, 17, 17, 16]
    days = (calendar["today"], calendar["first_depart"], calendar["last_return"])
    assert days == ("2027-01-20", "2027-01-21", "2028-01-20")
    # Every arc starts at `home`, so an arc is a TripRef and a flag; here every fare is the only one of its city.
    assert globe["arcs"] == [{**ref, "is_city_best": True} for ref in (LIM_REF, REK_REF, NCE_REF, TYO_REF)]
    breaks = ["break_8", "break_11"]
    assert globe["points"] == _rows(
        "city city_name iso2 nation lat lon is_gateway eligible status best",
        ("LIM", "Lima", "PE", "Peru", -12.0464, -77.0428, False, breaks, "WARMING_UP", LIM_REF),
        ("FUN", "Funafuti", "TV", "Tuvalu", -8.5167, 179.2083, False, ["break_11"], "NO_DATA", None),
        ("REK", "Reykjavik", "IS", "Iceland", 64.1466, -21.9426, False, ["long_weekend", *breaks], "VERIFIED", REK_REF),
        ("NCE", "Nice", "MC", "Monaco", 43.7102, 7.262, True, breaks, "VERIFIED", NCE_REF),
        ("TYO", "Tokyo", "JP", "Japan", 35.6762, 139.6503, False, ["break_11"], "VERIFIED", TYO_REF),
    )


def _unpriced(key: str, label: str, reason: str, limit: int | None, **changes: Any) -> dict[str, Any]:
    """The TripDetail of a trip without a fare; without `changes` also one without an answer and without history."""
    slot = key.split(":")[1]
    trip, _, break_id = slot.partition("@")
    return {
        "key": key, "slot": slot, "trip": trip, "break_id": break_id, "label": label, "status": "NO_DATA",
        "no_data_reason": reason, "fare": None, "alternatives": [], "baseline": None, "sample_days": 0,
        "required_days": 3, "scores": NO_SCORES, "is_best": False, "sparkline": None, "checked_at": None,
        "max_travel_minutes": limit, "self_transfer": False, **changes,
    }


def test_the_file_of_a_nation_with_a_deal(scenario: Exported) -> None:
    bundle = scenario.nation("IS")
    (city,) = bundle.pop("cities")
    assert bundle == {"schema_version": 2, "mode": "live", "nation": NATION_ROWS[2]}
    trips = city.pop("trips")
    assert city == {
        "code": "REK", "name": "Reykjavik", "lat": 64.1466, "lon": -21.9426, "airports": ["KEF", "RKV"],
        "is_gateway": False, "gateway_note": None, "located_in_iso2": "IS", "distance_km": 4198.6,
        "min_travel_minutes": 304, "eligible": ["long_weekend", "break_8", "break_11"], "status": "VERIFIED",
        "best": REK_REF,
    }
    fare = scenario.result.trips[REK].fare
    assert fare is not None
    samples = {0: 461, 7: 468, 14: 452, 21: 471, 29: 449, 36: 455, 43: 338}  # days after 2026-12-08
    option = {"days": 4, "origin": "JFK", "stops": 0, "booking_link": None}
    assert trips[0] == {
        "key": REK, "slot": "long_weekend", "trip": "long_weekend", "break_id": None, "label": "Long weekend",
        "status": "VERIFIED", "no_data_reason": None,
        "fare": {
            "price_usd": 338, "depart_date": "2027-06-03", "return_date": "2027-06-06", "days": 4,
            "outbound": {"from": "JFK", "to": "KEF", "departs": "2027-06-03T23:10", "arrives": "2027-06-04T08:55",
                         "minutes": 345, "stops": [], "airlines": ["Icelandair"]},
            "inbound": {"from": "KEF", "to": "JFK", "departs": "2027-06-06T19:50", "arrives": "2027-06-06T22:05",
                        "minutes": 375, "stops": [], "airlines": ["Icelandair"]},
            "bags": {"personal_item": 1, "cabin_bag": 1, "checked_bag": 0}, "source": "kiwi",
            "observed_at": "2027-01-20T16:17:12Z", "booking_link": None,
            "google_flights_link": fare.google_flights_link,
        },
        "alternatives": [
            {"price_usd": 361, "depart_date": "2027-06-10", "return_date": "2027-06-13", **option},
            {"price_usd": 489, "depart_date": "2027-03-04", "return_date": "2027-03-07", **option},
            {"price_usd": 495, "depart_date": "2027-03-11", "return_date": "2027-03-14", **option},
            {"price_usd": 502, "depart_date": "2027-08-19", "return_date": "2027-08-22", **option},
        ],
        "baseline": {"median": 458.0, "p25": 452.8, "min": 449, "max": 471, "sample_days": 6},
        "sample_days": 6, "required_days": 3, "scores": REK_REF["scores"], "is_best": True,
        "sparkline": {"start": "2026-12-08", "values": [samples.get(day) for day in range(44)]},
        "checked_at": "2027-01-20T16:17:12Z", "max_travel_minutes": 360, "self_transfer": False,
    }
    assert trips[1:] == [
        _unpriced("REK:break_8@spring-2027", "Spring break, 8+ days", "not_checked", 600),
        _unpriced("REK:break_11@spring-2027", "Spring break, 11+ days", "no_itinerary", 1440,
                  checked_at="2027-01-17T23:17:02Z"),
        # A trip whose price is too old keeps its history.
        _unpriced("REK:break_8@postgrad-2027", "After graduation, 8+ days", "stale", 600,
                  checked_at="2027-01-06T07:17:30Z", sample_days=1,
                  baseline={"median": 640.0, "p25": 640.0, "min": 640, "max": 640, "sample_days": 1},
                  sparkline={"start": "2027-01-06", "values": [640, *[None] * 14]}),
        _unpriced("REK:break_11@postgrad-2027", "After graduation, 11+ days", "not_checked", 1440),
    ]


def test_the_file_of_a_nation_without_a_price(scenario: Exported) -> None:
    bundle = scenario.nation("TV")
    assert bundle["nation"] == NATION_ROWS[1]
    (city,) = bundle["cities"]
    assert (city["status"], city["best"]) == ("NO_DATA", None)
    # The searches for Funafuti also allow a self-transfer.
    assert city["trips"] == [
        _unpriced("FUN:break_11@spring-2027", "Spring break, 11+ days", "lookup_failed", 1440, self_transfer=True),
        _unpriced(FUN, "After graduation, 11+ days", "lookup_failed", 1440, self_transfer=True,
                  checked_at="2027-01-06T07:17:30Z", sample_days=1,
                  baseline={"median": 2443.0, "p25": 2443.0, "min": 2443, "max": 2443, "sample_days": 1},
                  sparkline={"start": "2027-01-06", "values": [2443, *[None] * 14]}),
    ]


def test_a_trip_that_is_warming_up_and_one_whose_price_is_from_an_earlier_run(scenario: Exported) -> None:
    details = scenario.details()
    lima = details[LIM]
    option = {"days": 8, "origin": "JFK", "stops": 0, "booking_link": None}
    assert lima["alternatives"] == [
        {"price_usd": 612, "depart_date": "2027-03-04", "return_date": "2027-03-11", **option},
        {"price_usd": 640, "depart_date": "2027-03-06", "return_date": "2027-03-13", **option},
        {"price_usd": 655, "depart_date": "2027-03-07", "return_date": "2027-03-14", **option},
    ]
    assert (lima["status"], lima["scores"], lima["is_best"]) == ("WARMING_UP", LIM_REF["scores"], True)
    assert lima["baseline"] == {"median": 614.5, "p25": 606.3, "min": 598, "max": 631, "sample_days": 2}
    assert lima["sparkline"] == {"start": "2027-01-06", "values": [631, *[None] * 10, 598, None, None, None]}
    tokyo = details[TYO]
    assert (tokyo["status"], tokyo["alternatives"], tokyo["checked_at"]) == ("VERIFIED", [], "2027-01-17T23:17:02Z")
    assert tokyo["baseline"] == {"median": 1170.0, "p25": 1157.5, "min": 1150, "max": 1210, "sample_days": 4}


def test_a_gateway_city(scenario: Exported) -> None:
    (nice,) = scenario.nation("MC")["cities"]
    assert (nice["name"], nice["located_in_iso2"], nice["airports"]) == ("Nice", "FR", ["NCE"])
    assert (nice["is_gateway"], nice["gateway_note"]) == (True, NICE_NOTE)
    assert (nice["distance_km"], nice["min_travel_minutes"], nice["eligible"]) == (6407.3, 451, ["break_8", "break_11"])


def _telemetry_doc() -> dict[str, Any]:
    """The document of a live run at NOW: two requests that open the session, then four searches, one of them a
    follow-up and one without a response."""
    recorder = TelemetryRecorder(SETTINGS, previous=None, started_at=NOW, mode="live")
    requests: list[tuple[str | None, bool, Any, int | None, int]] = [
        (None, False, None, 200, 400), (None, False, None, 202, 150), (REK, False, "found", 200, 1200),
        (NCE, False, "empty", 200, 900), (NCE, True, "found", 200, 1000), (FUN, False, "error", None, 2500),
    ]
    for seq, (trip, follow_up, outcome, status, ms) in enumerate(requests, start=1):
        record = LookupRecord(seq, "kiwi", trip, "", follow_up, outcome, None, status, ms, 0, 0, None, None)
        recorder.record_lookup(record)
    recorder.set_provider_status("kiwi", "ok")
    recorder.set_lookup_run(stop_reason="all_checked", loop_seconds=18.25, trips_checked=2, trips_priced=2)
    recorder.set_freshness({"by_slot": {}})
    recorder.add_stage("lookups", requests=6, trips_checked=2, trips_priced=2)
    recorder.note("12 itineraries skipped (hidden-city tickets)")
    coverage = compute_coverage(CATALOG, _result(make_scored(REK), make_scored(LIM, sample_days=2)).trips)
    return recorder.finalize(
        finished_at=NOW + timedelta(seconds=19), deals_found=1, alerts_sent=1, coverage=coverage,
        baseline_maturity_pct=50.0,
    )


def test_telemetry_json(tmp_path: Path) -> None:
    exported = _export(tmp_path, _result(), doc=_telemetry_doc())
    requests = {"total": 6, "ok": 5, "errors": 1, "http_429": 0}
    latency = {"n": 6, "avg": 1025, "p50": 900, "p95": 2500, "max": 2500}
    lookups = {"attempted": 4, "found": 2, "empty": 1, "invalid": 0, "errors": 1, "follow_ups": 1, "trips_checked": 2,
               "trips_priced": 2, "median_answer_ms": 1000, "stop_reason": "all_checked", "loop_seconds": 18.3}
    coverage = {"nations_total": 5, "live": 1, "warming_up": 1, "no_data": 3, "gateway_mapped": 1, "cities_total": 5,
                "trips_total": 17, "trips_with_fares": 2, "trips_verified": 1, "trips_warming": 1}
    run = {
        "run_id": "2027-01-20T16:17:12Z", "started_at": "2027-01-20T16:17:12Z", "finished_at": "2027-01-20T16:17:31Z",
        "duration_s": 19.0, "mode": "live", "status": "HEALTHY", "reasons": [], "requests": requests,
        "latency_ms": latency, "by_provider": {"kiwi": {"status": "ok", "requests": requests, "latency_ms": latency}},
        "stages": {"lookups": {"requests": 6, "trips_checked": 2, "trips_priced": 2}}, "lookups": lookups,
        "deals_found": 1, "alerts_sent": 1, "coverage": coverage, "baseline_maturity_pct": 50.0,
        "notes": ["12 itineraries skipped (hidden-city tickets)"],
    }
    assert _read(exported.out / "telemetry.json") == {
        "schema_version": 2, "mode": "live", "generated_at": "2027-01-20T16:17:31Z",
        "health": {"status": "HEALTHY", "reasons": []},
        "schedule": {"cron": "17 * * * *", "cadence_hours": 6, "tolerance_minutes": 30,
                     "last_run_at": "2027-01-20T16:17:12Z", "last_counting_run_at": "2027-01-20T16:17:12Z",
                     "due_from": "2027-01-20T21:47:12Z"},
        "current": run,
        "runs": [run],
        "providers": {"kiwi": {"status": "ok", "last_ok_at": "2027-01-20T16:17:31Z", "last_error": None,
                               "requests": requests, "latency_ms": latency}},
        "lookups": lookups,
        "freshness": {"by_slot": {}},
        "coverage": coverage,
        "baseline_maturity_pct": 50.0,
    }


def test_telemetry_json_holds_the_bytes_of_the_state_file(tmp_path: Path) -> None:
    doc = telemetry_doc_fixture()
    save_telemetry(tmp_path / "state" / "telemetry.json", doc)
    exported = _export(tmp_path / "web", _result(), doc=MappingProxyType(doc))
    assert exported.files()["telemetry.json"] == (tmp_path / "state" / "telemetry.json").read_bytes()


# ---- fares, their references and their options -----------------------------------------------------------
def test_a_fare_whose_two_directions_differ() -> None:
    # From Dulles, back to Baltimore on an overnight flight that takes off the day before.
    link = "https://www.kiwi.com/en/booking?token=a"
    offer = make_offer(
        612, "2027-03-05", "2027-03-14", origin="IAD", home="BWI", dest="LIM", out_times=("22:40", "07:05", 1),
        back_times=("23:55", "10:20", 1), minutes=(565, 640), stops=(("MIA",), ("BOG", "LGW/LHR")),
        airlines=(("LATAM",), ("Avianca", "United")), bags=Bags(1, 0, 2), link=link,
    )
    trip = make_scored(LIM, offer=offer)
    assert trip.fare is not None
    dates = {"price_usd": 612, "depart_date": "2027-03-05", "return_date": "2027-03-14", "days": 10}
    assert fare_view(trip.fare) == {
        **dates,
        "outbound": {"from": "IAD", "to": "LIM", "departs": "2027-03-05T22:40", "arrives": "2027-03-06T07:05",
                     "minutes": 565, "stops": ["MIA"], "airlines": ["LATAM"]},
        "inbound": {"from": "LIM", "to": "BWI", "departs": "2027-03-13T23:55", "arrives": "2027-03-14T10:20",
                    "minutes": 640, "stops": ["BOG", "LGW/LHR"], "airlines": ["Avianca", "United"]},
        "bags": {"personal_item": 1, "cabin_bag": 0, "checked_bag": 2}, "source": "kiwi",
        "observed_at": "2027-01-20T16:17:12Z", "booking_link": link,
        "google_flights_link": trip.fare.google_flights_link,
    }
    assert option_view(offer) == {**dates, "origin": "IAD", "stops": 2, "booking_link": link}
    ref = trip_ref(trip, CATALOG)
    assert ref is not None
    assert {name: ref[name] for name in (*dates, "origin", "stops")} == {**dates, "origin": "IAD", "stops": 2}


@pytest.mark.parametrize(
    ("out", "back", "stops"),
    [((), (), 0), (("BOS",), (), 1), ((), ("LGW/LHR",), 1), (("LHR", "OSL"), ("BOS",), 2)],
)
def test_stops_is_the_larger_number_of_the_two_directions(
    out: tuple[str, ...], back: tuple[str, ...], stops: int
) -> None:
    offer = make_offer(338, "2027-06-03", "2027-06-06", stops=(out, back))
    ref = trip_ref(make_scored(REK, offer=offer), CATALOG)
    assert ref is not None
    assert (ref["stops"], option_view(offer)["stops"]) == (stops, stops)


def test_a_flight_home_across_the_date_line_counts_the_day_you_land_at_home() -> None:
    # It takes off in Funafuti early on Monday and lands in New York late on Sunday.
    offer = make_offer(2443, "2027-05-20", "2027-06-06", dest="FUN", back_times=("01:10", "23:40", -1))
    trip = make_scored(FUN, offer=offer)
    assert trip.fare is not None
    view = fare_view(trip.fare)
    assert (view["inbound"]["departs"], view["inbound"]["arrives"]) == ("2027-06-07T01:10", "2027-06-06T23:40")
    assert (view["return_date"], view["days"]) == ("2027-06-06", 18)
    assert (option_view(offer)["return_date"], option_view(offer)["days"]) == ("2027-06-06", 18)


def test_what_the_source_does_not_say_is_null_or_empty(tmp_path: Path) -> None:
    offer = make_offer(338, "2027-06-03", "2027-06-06", bags=None, airlines=((), ()), link=None)
    link = "https://kiwi.com/u/a1"
    other = make_offer(361, "2027-06-10", "2027-06-13", origin="PHL", stops=(("BOS",), ()), link=link)
    exported = _export(tmp_path, _result(make_scored(REK, offer=offer, alternatives=[other])))
    _assert_valid(exported)
    detail = exported.details()[REK]
    fare = detail["fare"]
    assert (fare["bags"], fare["booking_link"]) == (None, None)
    assert (fare["outbound"]["airlines"], fare["inbound"]["airlines"]) == ([], [])
    (option,) = detail["alternatives"]  # another departure day has its own airport, stops and link
    assert (option["origin"], option["stops"], option["booking_link"]) == ("PHL", 1, link)


def test_a_first_price_has_no_history(tmp_path: Path) -> None:
    start = SCENARIO_RUNS[0]  # 2026-12-08T07:17:42Z
    trip = make_trip(REK, ctx=make_ctx(start.date()))
    store = make_store((trip, "2026-12-08T07:17:42Z", [make_offer(461, "2027-06-03", "2027-06-06")]))
    result = process_run(
        SETTINGS, Secrets(), CATALOG, make_ingest(store, {REK}), data_dir=tmp_path / "data", now=start, telemetry=None,
        send_alerts=False, persist=False,
    )
    exported = _export(tmp_path / "web", result, now=start)
    _assert_valid(exported)
    _assert_rules(exported, CATALOG)
    detail = exported.details()[REK]
    assert (detail["status"], detail["baseline"], detail["sample_days"]) == ("WARMING_UP", None, 0)
    assert detail["sparkline"] == {"start": "2026-12-08", "values": [461]}
    stats = exported.summary["stats"]
    assert (stats["trips_with_fares"], stats["trips_warming"], stats["baseline_maturity_pct"]) == (1, 1, 0.0)
    assert (stats["cheapest"]["key"], stats["best_deal"], stats["deals_count"]) == (REK, None, 0)
    row = exported.nation("IS")["nation"]
    assert (row["coverage"], row["warmup_days"], row["best_deal"]) == ("WARMING_UP", 0, None)


def test_halves_are_rounded_away_from_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    facts = CityFacts(distance_km=1234.25, min_travel_minutes=90, eligible=("break_8",))
    monkeypatch.setattr(export_mod, "city_facts", lambda *_args: facts)
    monkeypatch.setattr(export_mod, "mean_point", lambda _points: (39.03125, -75.03125))
    builder = BundleBuilder(SETTINGS, CATALOG, _result(), mode="live")
    assert builder.city_detail(CATALOG.city("REK"))["distance_km"] == 1234.3
    assert builder.home() == {"lat": 39.0313, "lon": -75.0313}


# ---- settings and calendar -------------------------------------------------------------------------------
def test_the_settings_block_follows_the_settings() -> None:
    overrides = {
        "home_areas": [["PHL"], ["BWI", "DCA", "IAD"], ["JFK"], ["EWR"]], "search": {"horizon_days": 300},
        "trips": {"first_day_from_hour": 17}, "kiwi": {"max_requests_per_run": 40}, "state": {"fare_ttl_hours": 96},
        "history": {"min_baseline_days": 7}, "scoring": {"clamp_pct": 50}, "alerts": {"min_drop_pct": 12.5},
        "schedule": {"cadence_hours": 8, "cron": "17 */2 * * *"},
        "dashboard": {"url": "https://example.invalid/skywatch/"},
    }
    assert settings_block(make_settings(overrides)) == {
        "origins": ["EWR", "JFK", "PHL", "IAD", "BWI", "DCA"],
        "home_areas": [["PHL"], ["BWI", "DCA", "IAD"], ["JFK"], ["EWR"]], "horizon_days": 300,
        "first_day_from_hour": 17, "searches_per_scrape": 40, "fare_ttl_hours": 96, "min_baseline_days": 7,
        "alert_min_drop_pct": 12.5, "clamp_pct": 50, "cadence_hours": 8, "cron": "17 */2 * * *",
        "dashboard_url": "https://example.invalid/skywatch/",
    }


def test_the_calendar_block_on_the_reference_day() -> None:
    calendar = calendar_block(SETTINGS, make_ctx(TODAY))
    assert calendar.pop("note") == SETTINGS.calendar.note
    window = "id name first_day last_day days"
    spring, graduation = ("2027-03-04", "2027-03-14"), ("2027-05-17", "2027-07-16")
    assert calendar == {
        "name": "GW spring 2027", "today": "2026-12-08", "first_depart": "2026-12-09", "last_return": "2027-12-08",
        "trip_types": _rows(
            "trip label enabled depart_weekday days_min days_max max_travel_minutes return_max_travel_minutes",
            ("long_weekend", "Long weekend", True, "THU", 4, 4, 360, 405),
            ("break_8", "Break, 8+ days", True, None, 8, 10, 600, 645),
            ("break_11", "Break, 11+ days", True, None, 11, 21, 1440, 1440),
        ),
        "terms": _rows(window, ("spring-classes-2027", "Spring classes", "2027-01-11", "2027-04-28", 108)),
        "breaks": _rows(
            window, ("spring-2027", "Spring break", *spring, 11), ("postgrad-2027", "After graduation", *graduation, 61)
        ),
        "blackouts": _rows(
            window,
            ("fall-finals-2026", "Fall finals", "2026-12-11", "2026-12-17", 7),
            ("spring-finals-2027", "Spring finals", "2027-05-01", "2027-05-07", 7),
            ("commencement-2027", "Commencement weekend", "2027-05-13", "2027-05-16", 4),
        ),
        "slots": _rows(
            "id trip break_id label first_depart last_return options",
            ("long_weekend", "long_weekend", None, "Long weekend", "2026-12-24", "2027-12-05", 47),
            ("break_8@spring-2027", "break_8", "spring-2027", "Spring break, 8+ days", *spring, 9),
            ("break_11@spring-2027", "break_11", "spring-2027", "Spring break, 11+ days", *spring, 1),
            ("break_8@postgrad-2027", "break_8", "postgrad-2027", "After graduation, 8+ days", *graduation, 159),
            ("break_11@postgrad-2027", "break_11", "postgrad-2027", "After graduation, 11+ days", *graduation, 506),
        ),
    }


def test_trip_types_follow_the_trip_rules() -> None:
    trips = {
        "return_slack_minutes": 30, "long_weekend": {"depart_weekday": "WED", "nights": 4},
        "break_8": {"days_max": 8, "max_travel_minutes": None},
        "break_11": {"enabled": False, "days_max": 14, "max_travel_minutes": 900, "return_slack_minutes": 60},
    }
    settings = make_settings({"calendar": {"note": None}, "trips": trips})
    calendar = calendar_block(settings, make_ctx(TODAY, settings))
    assert calendar["note"] is None
    assert [tuple(info.values()) for info in calendar["trip_types"]] == [
        ("long_weekend", "Long weekend", True, "WED", 5, 5, 360, 390),
        ("break_8", "Break, 8 days", True, None, 8, 8, None, None),
        ("break_11", "Break, 11+ days", False, None, 11, 14, 900, 960),
    ]
    # A disabled type stays in the list and has no slot.
    assert [(slot["id"], slot["label"]) for slot in calendar["slots"]] == [
        ("long_weekend", "Long weekend"),
        ("break_8@spring-2027", "Spring break, 8 days"),
        ("break_8@postgrad-2027", "After graduation, 8 days"),
    ]


def test_an_airport_has_an_hour_for_class_days_only_when_the_settings_name_it() -> None:
    settings = make_settings({"trips": {"first_day_from_hour": 6, "class_day_from_hour": {"JFK": 0, "DCA": 6}}})
    origins = BundleBuilder(settings, CATALOG, _result(), mode="live").origins()
    found = {origin["iata"]: origin["class_day_from_hour"] for origin in origins}
    assert found == {"EWR": None, "JFK": 0, "PHL": None, "IAD": 17, "BWI": 17, "DCA": 6}


def test_terms_breaks_and_blackouts_are_listed_by_first_day_then_id() -> None:
    def window(window_id: str, first_day: str, last_day: str = "2027-08-30") -> dict[str, str]:
        return {"id": window_id, "name": window_id, "first_day": first_day, "last_day": last_day}

    breaks = [window("b", "2027-08-02"), window("c", "2027-06-01", "2027-06-20")]
    blackouts = [window("c", "2027-08-02"), window("b", "2027-08-01"), window("a", "2027-08-02")]
    terms = [window("b", "2027-08-23"), window("a", "2027-01-11", "2027-04-28")]
    settings = make_settings({"calendar": {"terms": terms, "breaks": breaks, "blackouts": blackouts}})
    calendar = calendar_block(settings, make_ctx(TODAY, settings))
    assert [entry["id"] for entry in calendar["terms"]] == ["a", "b"]
    assert [entry["id"] for entry in calendar["breaks"]] == ["c", "b"]
    assert [entry["id"] for entry in calendar["blackouts"]] == ["b", "a", "c"]


def test_terms_breaks_and_blackouts_stay_in_the_list_when_they_are_over() -> None:
    now, later = (calendar_block(SETTINGS, make_ctx(day)) for day in (TODAY, TODAY + timedelta(days=200)))
    for kind in ("terms", "breaks", "blackouts"):
        assert later[kind] == now[kind] != []


# ---- counts and picks ------------------------------------------------------------------------------------
def test_stats_count_deals_and_alert_grade_trips(tmp_path: Path) -> None:
    result = _result(
        make_scored(REK, 338, median=458.0),  # GREAT_DEAL, drop 26.2
        make_scored(TYO, 400, median=500.0, fresh=False),  # GREAT_DEAL, drop exactly 20.0, price of an earlier run
        make_scored("TYO:break_11@postgrad-2027", 801, median=1000.0),  # GREAT_DEAL, drop 19.9
        make_scored(NCE, 650, median=728.0),  # GOOD_DEAL, drop 10.7
        make_scored("NCE:break_11@spring-2027", 800, median=780.0),  # TYPICAL
        make_scored("REK:break_8@spring-2027", 300, median=None),  # WARMING_UP
        make_scored(LIM, 200, median=458.0, sample_days=2),  # WARMING_UP, the cheapest
    )
    exported = _export(tmp_path, result)
    _assert_rules(exported, CATALOG)
    stats = exported.summary["stats"]
    assert (stats["trips_verified"], stats["deals_count"], stats["alert_grade_count"]) == (5, 4, 2)
    assert (stats["cheapest"]["key"], stats["best_deal"]["key"]) == (LIM, REK)
    assert (stats["nations_live"], stats["nations_warming"], stats["nations_no_data"]) == (3, 1, 1)
    assert stats["baseline_maturity_pct"] == 71.4  # 5 of 7


def test_the_cheapest_trip_the_best_deal_and_the_best_of_each_type_can_differ(tmp_path: Path) -> None:
    deal, graduation, unpriced = "REK:break_8@spring-2027", "REK:break_8@postgrad-2027", "REK:break_11@spring-2027"
    result = _result(
        make_scored(REK, 300, median=458.0, sample_days=2),  # WARMING_UP, the cheapest
        make_scored(deal, 700, median=900.0, sample_days=4),  # VERIFIED, the best deal
        make_scored(graduation, 650, median=640.0, sample_days=1),  # WARMING_UP, the cheapest break of 8+ days
        make_scored(unpriced, None, median=500.0, sample_days=9, no_data_reason="lookup_failed"),
    )
    exported = _export(tmp_path, result)
    _assert_valid(exported)
    _assert_rules(exported, CATALOG)
    bundle = exported.nation("IS")
    row = bundle["nation"]
    assert (row["cheapest"]["key"], row["best_deal"]["key"]) == (REK, deal)
    by_trip = {trip: ref and ref["key"] for trip, ref in row["by_trip"].items()}
    assert by_trip == {"long_weekend": REK, "break_8": graduation, "break_11": None}
    # The nine days of the trip without a fare do not count.
    assert (row["coverage"], row["trips_with_fares"], row["trips_verified"], row["warmup_days"]) == ("LIVE", 3, 1, 4)
    assert bundle["cities"][0]["best"]["key"] == deal
    arcs = [(arc["key"], arc["is_city_best"]) for arc in exported.summary["globe"]["arcs"]]
    assert arcs == [(REK, False), (deal, True), (graduation, False)]


def test_the_gateway_note_falls_back_to_the_city_and_a_restriction_is_copied() -> None:
    doc = small_catalog_doc()
    nations = {nation["iso2"]: nation for nation in doc["nations"]}
    nations["MC"].update(is_gateway=False, gateway_note=None)
    nations["IS"].update(restricted=True, restriction_note="Entry needs a permit.")
    catalog = catalog_from_dict(doc)
    builder = BundleBuilder(SETTINGS, catalog, _result(), mode="live")
    monaco = builder.nation_summary(catalog.nation("MC"))
    assert (monaco["is_gateway"], monaco["gateway_note"]) == (True, NICE_NOTE)
    iceland = builder.nation_summary(catalog.nation("IS"))
    assert (iceland["restricted"], iceland["restriction_note"]) == (True, "Entry needs a permit.")


# ---- the whole catalog and empty cases -------------------------------------------------------------------
@pytest.mark.parametrize(
    ("fill", "run_day", "overrides"),
    [(1.0, "2026-12-08", {}), (0.4, "2027-08-01", {}), (0.0, "2027-08-01", {"long_weekend": {"enabled": False}})],
    ids=["every-trip-priced", "cities-without-trips", "no-active-slot"],
)
def test_the_real_catalog_gives_one_valid_file_per_nation(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, fill: float, run_day: str, overrides: dict[str, Any]
) -> None:
    settings = make_settings({"trips": overrides})
    result = synthetic_result(REAL_CATALOG, fill=fill, run_day=run_day, settings=settings)
    with caplog.at_level(logging.WARNING, logger="skywatch.export"):
        exported = _export(tmp_path, result, settings=settings, catalog=REAL_CATALOG)
    assert caplog.records == []  # no file is over its budget
    iso2s = [nation.iso2 for nation in REAL_CATALOG.nations]
    assert exported.counts == {"files_written": len(iso2s) + 2, "files_unchanged": 0, "files_removed": 0}
    assert set(exported.files()) == {f"nations/{iso2}.json" for iso2 in iso2s} | {"summary.json", "telemetry.json"}
    _assert_valid(exported)
    _assert_rules(exported, REAL_CATALOG)
    summary = exported.summary
    assert [row["iso2"] for row in summary["nations"]] == iso2s  # master order, then cities, then slots
    assert list(exported.details()) == [trip.key for trip in trip_universe(REAL_CATALOG, result.ctx)]
    slots = [slot["id"] for slot in summary["calendar"]["slots"]]
    for iso2 in iso2s:
        for city in exported.nation(iso2)["cities"]:
            assert [t["slot"] for t in city["trips"]] == [s for s in slots if s.partition("@")[0] in city["eligible"]]


def test_after_the_last_break_a_far_city_has_no_trip(tmp_path: Path) -> None:
    exported = _export(tmp_path, synthetic_result(CATALOG, run_day="2027-08-01"))
    assert [slot["id"] for slot in exported.summary["calendar"]["slots"]] == ["long_weekend"]
    assert list(exported.details()) == [REK]
    bundle = exported.nation("PE")
    (lima,) = bundle["cities"]
    assert (lima["trips"], lima["status"], lima["best"]) == ([], "NO_DATA", None)
    assert lima["eligible"] == ["break_8", "break_11"]
    row = bundle["nation"]
    assert (row["coverage"], row["trips_total"], row["warmup_days"]) == ("NO_DATA", 0, 0)
    assert (row["cheapest"], row["best_deal"], row["by_trip"]) == (None, None, NO_TRIPS)


# ---- small views -----------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("series", "days", "start", "values"),
    [
        ({"2027-01-12": 380, "2027-01-14": 360, "2027-01-20": 338}, 60, "2027-01-12",
         [380, None, 360, None, None, None, None, None, 338]),
        ({"2027-01-12": 380, "2027-01-20": 338}, 9, "2027-01-12", [380, *[None] * 7, 338]),
        ({"2027-01-12": 380, "2027-01-20": 338}, 8, "2027-01-20", [338]),
        ({"2027-01-18": 380}, 60, "2027-01-18", [380, None, None]),
        ({"2027-01-19": 380, "2027-01-21": 999}, 60, "2027-01-19", [380, None]),
    ],
    ids=["gaps", "first-day-at-the-limit", "first-day-too-old", "no-price-on-the-run-day", "a-later-day-is-left-out"],
)
def test_a_sparkline_holds_the_days_up_to_the_run_day(
    series: dict[str, int], days: int, start: str, values: list[int | None]
) -> None:
    assert sparkline(series, "2027-01-20", days) == {"start": start, "values": values}


def test_views_without_a_price_or_prior_days_are_null() -> None:
    assert trip_ref(None, CATALOG) is None
    assert trip_ref(make_scored("LIM:break_11@spring-2027", None), CATALOG) is None
    assert sparkline({}, RUN_DAY, 60) is None
    assert sparkline({"2026-10-01": 500}, RUN_DAY, 60) is None
    assert baseline_view(None) is None
    stats = {"median": 458.0, "p25": 452.8, "min": 449, "max": 471, "sample_days": 6, "window_days": 180}
    assert baseline_view(stats) == {"median": 458.0, "p25": 452.8, "min": 449, "max": 471, "sample_days": 6}


def test_the_days_a_score_needs_and_the_length_of_the_sparkline_come_from_the_settings() -> None:
    settings = make_settings({"history": {"min_baseline_days": 7, "sparkline_days": 8}})
    detail = trip_detail(make_scored(REK, sample_days=6), settings, RUN_DAY, is_best=False)
    assert (detail["required_days"], detail["is_best"]) == (7, False)
    assert detail["sparkline"] == {"start": "2027-01-13", "values": [458, *[None] * 6, 338]}


# ---- writing ---------------------------------------------------------------------------------------------
def test_unchanged_files_are_not_written_again(tmp_path: Path) -> None:
    result = synthetic_result(CATALOG, fill=0.6)
    first = _export(tmp_path / "a", result)
    assert _export(tmp_path / "b", result).files() == first.files()

    def stamps() -> dict[str, tuple[int, int]]:
        found = [(name, (tmp_path / "a" / name).stat()) for name in first.files()]
        return {name: (stat.st_ino, stat.st_mtime_ns) for name, stat in found}

    before = stamps()
    again = _export(tmp_path / "a", result)
    assert again.counts == {"files_written": 0, "files_unchanged": 7, "files_removed": 0}
    assert stamps() == before


def test_a_new_price_changes_the_summary_and_the_file_of_its_nation(tmp_path: Path) -> None:
    before = _export(tmp_path, _result(make_scored(REK, 338), make_scored(TYO, 1160))).files()
    again = _export(tmp_path, _result(make_scored(REK, 331), make_scored(TYO, 1160)))
    assert again.counts == {"files_written": 2, "files_unchanged": 5, "files_removed": 0}
    assert [name for name, data in again.files().items() if data != before[name]] == ["nations/IS.json", "summary.json"]


def test_generated_at_is_the_start_of_the_run_and_nation_files_hold_no_export_time(tmp_path: Path) -> None:
    result = synthetic_result(CATALOG)
    _export(tmp_path, result)
    # Another zone, with microseconds: written in UTC, to the second.
    later = datetime(2027, 1, 20, 17, 20, 42, 999_999, tzinfo=timezone(timedelta(hours=-5)))
    again = _export(tmp_path, result, now=later)
    assert again.summary["generated_at"] == "2027-01-20T22:20:42Z"
    assert again.counts == {"files_written": 1, "files_unchanged": 6, "files_removed": 0}


def test_an_export_replaces_every_file_of_another_mode(tmp_path: Path) -> None:
    assert get_args(BundleMode) == ("live", "mock", "demo")
    result = _result(make_scored(REK))
    for mode in ("demo", "live", "mock", "live"):
        exported = _export(tmp_path, result, mode=mode, doc={**telemetry_doc_fixture(), "mode": mode})
        assert exported.counts == {"files_written": 7, "files_unchanged": 0, "files_removed": 0}, mode
        assert {json.loads(data)["mode"] for data in exported.files().values()} == {mode}


@pytest.mark.parametrize("before", [b"", b"{", "Côte".encode("latin-1"), "{}".encode("utf-16")])
def test_an_export_replaces_a_damaged_file(tmp_path: Path, before: bytes) -> None:
    result = _result(make_scored(REK))
    good = _export(tmp_path, result).files()
    for name in good:
        (tmp_path / name).write_bytes(before)
    again = _export(tmp_path, result)
    assert again.counts == {"files_written": 7, "files_unchanged": 0, "files_removed": 0}
    assert again.files() == good


def test_files_of_nations_that_are_gone_are_removed_and_other_files_stay(tmp_path: Path) -> None:
    (tmp_path / "nations").mkdir()
    for name in ("nations/XK.json", "nations/AA.json", "nations/notes.txt", "other.json"):
        (tmp_path / name).write_text("{}\n", encoding="utf-8")
    exported = _export(tmp_path, _result())
    assert exported.counts == {"files_written": 7, "files_unchanged": 0, "files_removed": 2}
    names = set(exported.files())
    assert names.isdisjoint({"nations/XK.json", "nations/AA.json"})
    assert {"nations/notes.txt", "other.json"} <= names


def test_nations_home_airports_cities_and_runs_have_a_line_each(scenario: Exported) -> None:
    def lines(name: str) -> list[Any]:
        """The lines of a file that are a JSON object of their own."""
        text = (scenario.out / name).read_text(encoding="utf-8")
        return [json.loads(line.rstrip(",")) for line in text.splitlines() if line.startswith('{"')]

    summary = scenario.summary
    assert lines("summary.json") == [*summary["nations"], *summary["origins"]]
    assert lines("nations/IS.json") == scenario.nation("IS")["cities"]
    assert lines("telemetry.json") == telemetry_doc_fixture()["runs"]


@pytest.mark.parametrize("spare", [0, -1], ids=["at-the-budget", "one-byte-over"])
def test_a_file_over_its_budget_is_written_with_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, spare: int
) -> None:
    budgets = {"SUMMARY_BUDGET_BYTES": 1_572_864, "NATION_BUDGET_BYTES": 81_920, "TELEMETRY_BUDGET_BYTES": 256_000}
    assert {name: getattr(export_mod, name) for name in budgets} == budgets
    result = _result()
    files = _export(tmp_path / "a", result).files()
    nations = {name.partition("/")[2]: len(data) for name, data in files.items() if name.startswith("nations/")}
    largest = max(nations, key=lambda name: nations[name])
    monkeypatch.setattr(export_mod, "SUMMARY_BUDGET_BYTES", len(files["summary.json"]) + spare)
    monkeypatch.setattr(export_mod, "NATION_BUDGET_BYTES", nations[largest] + spare)
    monkeypatch.setattr(export_mod, "TELEMETRY_BUDGET_BYTES", len(files["telemetry.json"]) + spare)
    with caplog.at_level(logging.WARNING, logger="skywatch.export"):
        exported = _export(tmp_path / "b", result)
    assert exported.files() == files
    warned = [record.getMessage().split()[1] for record in caplog.records if record.levelno == logging.WARNING]
    assert warned == ([largest, "summary.json", "telemetry.json"] if spare < 0 else [])
