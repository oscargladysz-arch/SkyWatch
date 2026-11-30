"""JSON Schemas of the web bundles (ARCHITECTURE.md §9): strictness, parity with the TS contract, validation."""

from __future__ import annotations

import copy
import json
import re
import typing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from skywatch import models
from skywatch.catalog import load_catalog
from skywatch.config import Secrets
from skywatch.engine import process_run
from skywatch.export import export_bundles
from skywatch.models import IngestResult
from skywatch.paths import ROOT, SCHEMAS_DIR, TARGETS_PATH
from tests.fixtures.engine.factory import (
    make_fare,
    make_settings,
    small_catalog,
    small_scenario,
    synthetic_result,
    telemetry_doc_fixture,
)

SCHEMA_NAMES = ("summary", "nation", "telemetry")
SETTINGS = make_settings()


def schema(name: str) -> dict[str, Any]:
    return json.loads((SCHEMAS_DIR / f"{name}.schema.json").read_text(encoding="utf-8"))


def validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(schema(name))


def errors(name: str, doc: Any) -> list[str]:
    return [f"{list(e.absolute_path)}: {e.message}" for e in validator(name).iter_errors(doc)]


def assert_valid(name: str, doc: Any) -> None:
    found = errors(name, doc)
    assert not found, "\n".join(found[:10])


# --------------------------------------------------------------------------- schema hygiene


@pytest.mark.parametrize("name", SCHEMA_NAMES)
def test_schema_is_valid_draft_2020_12(name):
    doc = schema(name)
    assert doc["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    Draft202012Validator.check_schema(doc)


def _objects(node: Any, path: str = "#"):
    if isinstance(node, dict):
        if "properties" in node:
            yield path, node
        for key, value in node.items():
            yield from _objects(value, f"{path}/{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            yield from _objects(value, f"{path}/{i}")


@pytest.mark.parametrize("name", SCHEMA_NAMES)
def test_every_object_is_closed_and_every_key_required(name):
    checked = 0
    for path, node in _objects(schema(name)):
        if node.get("type") != "object":
            continue  # if/then/else property overlays
        checked += 1
        assert node.get("additionalProperties") is False, path
        assert set(node.get("required", [])) == set(node["properties"]), path
    assert checked >= 5


def test_shared_definitions_are_identical_across_files():
    defs = {name: schema(name)["$defs"] for name in SCHEMA_NAMES}
    seen: dict[str, tuple[str, Any]] = {}
    shared = 0
    for name, block in defs.items():
        for key, value in block.items():
            if key in seen:
                shared += 1
                assert value == seen[key][1], f"$defs/{key} differs between {seen[key][0]} and {name}"
            else:
                seen[key] = (name, value)
    assert shared >= 10


@pytest.mark.parametrize(
    ("definition", "literal"),
    [
        ("Mode", models.BundleMode),
        ("RunMode", models.RunMode),
        ("RouteStatus", models.RouteStatus),
        ("DealTier", models.DealTier),
        ("NationCoverage", models.NationCoverage),
        ("TripWindow", models.TripWindow),
        ("FareSource", models.FareSource),
        ("HealthStatus", models.HealthStatus),
        ("ProviderStatus", models.ProviderStatus),
    ],
)
def test_enums_match_python_contracts(definition, literal):
    for name in SCHEMA_NAMES:
        block = schema(name)["$defs"].get(definition)
        if block is not None:
            assert block["enum"] == list(typing.get_args(literal)), (name, definition)


def test_origin_enum_matches_settings():
    assert schema("summary")["$defs"]["OriginCode"]["enum"] == list(SETTINGS.origins)


# --------------------------------------------------------------------------- parity with ARCHITECTURE.md §9


def _ts_block() -> str:
    text = (ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")
    section = text[text.index("## 9. Web bundles"):text.index("## 10.")]
    return section[section.index("```ts") + 5:section.rindex("```")]


def _strip_comments(text: str) -> str:
    return re.sub(r"//[^\n]*", "", re.sub(r"/\*.*?\*/", "", text, flags=re.S))


def _fields(body: str) -> dict[str, str]:
    """Top-level ``name: type`` members of a TS object body."""
    parts, buf, depth = [], [], 0
    for ch in _strip_comments(body):
        if ch in "{<(":
            depth += 1
        elif ch in "}>)":
            depth -= 1
        if ch in ";\n" and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    out = {}
    for part in parts:
        m = re.match(r"\s*(\w+)\??\s*:\s*(.+)", part, re.S)
        if m:
            out[m.group(1)] = m.group(2).strip()
    return out


def _interfaces() -> dict[str, tuple[dict[str, str], list[str]]]:
    block = _ts_block()
    out = {}
    for m in re.finditer(r"export interface (\w+)(?:\s+extends\s+([\w, ]+))?\s*\{", block):
        depth, i = 1, m.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(block[i], 0)
            i += 1
        extends = [e.strip() for e in (m.group(2) or "").split(",") if e.strip()]
        out[m.group(1)] = (_fields(block[m.end():i - 1]), extends)
    return out


SCHEMA_OF = {
    "SummaryBundle": ("summary", None), "OriginInfo": ("summary", "OriginInfo"), "RouteRef": ("summary", "RouteRef"),
    "GlobalStats": ("summary", "GlobalStats"), "NationSummary": ("summary", "NationSummary"),
    "GlobePoint": ("summary", "GlobePoint"), "GlobeArc": ("summary", "GlobeArc"),
    "NationBundle": ("nation", None), "CityDetail": ("nation", "CityDetail"), "RouteDetail": ("nation", "RouteDetail"),
    "BaselineStats": ("nation", "BaselineStats"), "Sparkline": ("nation", "Sparkline"), "FareView": ("nation", "FareView"),
    "LatencyStats": ("telemetry", "LatencyStats"), "RequestCounts": ("telemetry", "RequestCounts"),
    "Coverage": ("telemetry", "Coverage"), "RunRecord": ("telemetry", "RunRecord"),
    "ProviderHealth": ("telemetry", "ProviderHealth"), "SerpQuota": ("telemetry", "SerpQuota"),
    "AirportHealth": ("telemetry", "AirportHealth"), "TelemetryDoc": ("telemetry", None),
}


def _resolve(doc: dict, node: dict) -> dict:
    while "$ref" in node:
        node = doc["$defs"][node["$ref"].rsplit("/", 1)[1]]
    return node


def _schema_props(name: str, definition: str | None) -> tuple[dict, dict]:
    doc = schema(name)
    return doc, (doc if definition is None else doc["$defs"][definition])["properties"]


def test_every_ts_interface_is_mirrored_by_a_schema():
    interfaces = _interfaces()
    assert set(interfaces) - {"Scores"} == set(SCHEMA_OF)
    for iface, (fields, extends) in interfaces.items():
        if iface == "Scores":
            continue
        expected = set(fields)
        for parent in extends:
            expected |= set(interfaces[parent][0])
        _, props = _schema_props(*SCHEMA_OF[iface])
        assert set(props) == expected, iface


@pytest.mark.parametrize(
    ("iface", "field", "schema_name", "definition"),
    [
        ("SummaryBundle", "settings", "summary", None),
        ("SummaryBundle", "globe", "summary", None),
        ("NationSummary", "centroid", "summary", "NationSummary"),
        ("TelemetryDoc", "health", "telemetry", None),
        ("TelemetryDoc", "schedule", "telemetry", None),
        ("TelemetryDoc", "providers", "telemetry", None),
        ("RunRecord", "stages", "telemetry", "RunRecord"),
    ],
)
def test_inline_ts_objects_are_mirrored(iface, field, schema_name, definition):
    ts_type = _interfaces()[iface][0][field]
    doc, props = _schema_props(schema_name, definition)
    node = _resolve(doc, props[field])
    assert set(node["properties"]) == set(_fields(ts_type.strip()[1:-1]))
    if field == "stages":
        for stage, inner in _fields(ts_type.strip()[1:-1]).items():
            assert set(node["properties"][stage]["properties"]) == set(_fields(inner.strip()[1:-1]))
    if field == "providers":
        serp = _resolve(doc, node["properties"]["serpapi"])
        assert set(serp["properties"]) == set(_interfaces()["ProviderHealth"][0]) | {"quota"}


# --------------------------------------------------------------------------- exported bundles validate


def _export(tmp_path: Path, result, *, catalog=None, mode="live", now=None) -> Path:
    out = tmp_path / "web"
    export_bundles(SETTINGS, catalog or small_catalog(), result, telemetry_doc_fixture(), out_dir=out, mode=mode,
                   now=now or datetime(2026, 11, 8, 0, 5, tzinfo=UTC))
    return out


def _assert_bundles_valid(out: Path) -> None:
    assert_valid("summary", json.loads((out / "summary.json").read_text()))
    for path in sorted((out / "nations").glob("*.json")):
        assert_valid("nation", json.loads(path.read_text()))
    assert_valid("telemetry", json.loads((out / "telemetry.json").read_text()))


def test_verified_scenario_bundles_validate(tmp_path):
    _assert_bundles_valid(_export(tmp_path, small_scenario(tmp_path / "data")))


def test_day_one_and_empty_bundles_validate(tmp_path):
    now = datetime(2026, 11, 29, 12, tzinfo=UTC)
    fares = [make_fare("JFK", "BCN", 500, observed=now), make_fare("EWR", "NCE", 650, observed=now, nights=6)]
    for label, ingest in (("day1", IngestResult(fares=fares)), ("empty", IngestResult())):
        result = process_run(SETTINGS, Secrets(), small_catalog(), ingest, data_dir=tmp_path / label / "data", now=now,
                             telemetry=None, send_alerts=False, persist=True, mode="demo")
        _assert_bundles_valid(_export(tmp_path / label, result, mode="demo", now=now))


@pytest.mark.skipif(not TARGETS_PATH.exists(), reason="config/targets.json not built yet")
def test_real_catalog_bundles_validate(tmp_path):
    catalog = load_catalog()
    _assert_bundles_valid(_export(tmp_path, synthetic_result(catalog, fill=0.3), catalog=catalog,
                                  now=datetime(2026, 11, 29, 6, tzinfo=UTC)))


def test_telemetry_fixture_validates():
    doc = telemetry_doc_fixture()
    assert_valid("telemetry", doc)
    assert doc["current"] == doc["runs"][-1]


def test_agent1_telemetry_recorder_output_validates():
    telemetry = pytest.importorskip("skywatch.telemetry")
    t0 = datetime(2026, 11, 29, 12, tzinfo=UTC)
    recorder = telemetry.TelemetryRecorder(SETTINGS, previous=None, started_at=t0, mode="live")
    recorder.record_request(provider="travelpayouts", endpoint="prices_for_dates", origin="JFK", status_code=200,
                            latency_ms=312.0, ok=True)
    recorder.record_request(provider="travelpayouts", endpoint="prices_for_dates", origin="EWR", status_code=429,
                            latency_ms=95.0, ok=False, attempts=2, http_429=1, error="HTTP 429")
    coverage = {"nations_total": 167, "live": 0, "warming_up": 1, "no_data": 166, "gateway_mapped": 4,
                "cities_total": 336, "routes_total": 2016, "routes_with_fares": 2, "routes_verified": 0, "routes_warming": 2}
    airport_routes = {o: {"routes_tracked": 336, "routes_with_fares": 0, "routes_verified": 0} for o in SETTINGS.origins}
    doc = recorder.finalize(finished_at=t0 + timedelta(minutes=3), fares_found=2, routes_updated=2, deals_found=0,
                            alerts_sent=0, coverage=coverage, baseline_maturity_pct=0.0, airport_routes=airport_routes)
    assert_valid("telemetry", doc)
    interim = recorder.interim()  # the shape the alert email footer reads
    assert set(interim) == {"requests", "latency_ms", "success_pct", "status"}


# --------------------------------------------------------------------------- negative cases


@pytest.fixture(scope="module")
def sample(tmp_path_factory) -> dict[str, Any]:
    tmp = tmp_path_factory.mktemp("schema-sample")
    out = _export(tmp, small_scenario(tmp / "data"))
    return {
        "summary": json.loads((out / "summary.json").read_text()),
        "nation": json.loads((out / "nations" / "ES.json").read_text()),
        "telemetry": telemetry_doc_fixture(),
    }


def _bcn_jfk(nation: dict) -> dict:
    bcn = next(c for c in nation["cities"] if c["code"] == "BCN")
    return next(r for r in bcn["routes"] if r["origin"] == "JFK")


MUTATIONS = {
    "extra top-level key": ("summary", lambda d: d.update(extra=1)),
    "missing key": ("summary", lambda d: d["stats"].pop("deals_count")),
    "unknown tier": ("summary", lambda d: d["globe"]["arcs"][0].update(tier="MEGA_DEAL", status="VERIFIED")),
    "lowercase color": ("summary", lambda d: d["globe"]["arcs"][0].update(provisional_color="#00e676")),
    "unknown origin": ("summary", lambda d: d["settings"]["origins"].append("LGA")),
    "bad timestamp": ("summary", lambda d: d.update(generated_at="2026-11-08 00:05")),
    "warming route with a drop": ("nation", lambda d: _bcn_jfk(d).update(status="WARMING_UP")),
    "verified route without tier": ("nation", lambda d: _bcn_jfk(d).update(tier=None)),
    "NO_DATA route with a fare": ("nation", lambda d: _bcn_jfk(d).update(
        status="NO_DATA", drop_pct=None, deal_score=None, tier=None, color=None)),
    "five routes": ("nation", lambda d: d["cities"][0]["routes"].pop()),
    "sparkline leading null": ("nation", lambda d: _bcn_jfk(d)["sparkline"]["values"].insert(0, None)),
    "baseline with as_of": ("nation", lambda d: _bcn_jfk(d)["baseline"].update(as_of="2026-11-08")),
    "missing airport": ("telemetry", lambda d: d["airports"].pop("DCA")),
    "unknown provider status": ("telemetry", lambda d: d["providers"]["serpapi"].update(status="sleepy")),
    "too many runs": ("telemetry", lambda d: d["runs"].extend([d["runs"][0]] * 59)),
}


@pytest.mark.parametrize("case", sorted(MUTATIONS))
def test_schema_rejects_contract_violations(sample, case):
    name, mutate = MUTATIONS[case]
    doc = copy.deepcopy(sample[name])
    assert_valid(name, doc)
    mutate(doc)
    assert errors(name, doc), f"{case} should be rejected"
