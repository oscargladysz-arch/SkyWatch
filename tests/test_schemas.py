"""The JSON schemas of the bundles (ARCHITECTURE.md §9.6, §9.7).

The tests parse the TypeScript block of §9 and hold the three schemas to it: bundles.ts is a copy of the block, every
interface and every union is mirrored, every object is closed, and the enums equal the Python sources. The files of a
live, a mock and a demo run and the telemetry documents of every health row are valid, and a document with one wrong
member is not.
"""

from __future__ import annotations

import copy
import functools
import itertools
import json
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple, get_args

import pytest
import yaml
from jsonschema import Draft202012Validator

from skywatch import models, run
from skywatch.demo.seed import seed_demo
from skywatch.export import export_bundles
from skywatch.models import HealthStatus, LookupRecord, Outcome, ProviderStatus, RunMode, StopReason
from skywatch.paths import ROOT, SCHEMAS_DIR, SETTINGS_PATH
from skywatch.telemetry import TelemetryRecorder
from skywatch.trips import WEEKDAY_NAMES
from tests.fixtures.core import NOW, make_settings, small_catalog
from tests.fixtures.engine.factory import small_scenario, synthetic_result, telemetry_doc_fixture

ARCHITECTURE = ROOT / "ARCHITECTURE.md"
BUNDLES_TS = ROOT / "web" / "src" / "types" / "bundles.ts"
ROOTS = {"summary": "SummaryBundle", "nation": "NationBundle", "telemetry": "TelemetryDoc"}
OPEN_MAPS: dict[str, set[str]] = {
    "summary": set(),
    "nation": set(),
    "telemetry": {
        "/properties/providers",
        "/$defs/RunRecord/properties/by_provider",
        "/$defs/RunRecord/properties/stages",
        "/$defs/RunRecord/properties/stages/additionalProperties",
        "/$defs/Freshness/properties/by_slot",
    },
}
OVERLAID = {"TripDetail", "TripRef", "GlobeArc"}  # the interfaces with the status rules of §9.4
# Every format definition with the text members that have the format; any other text member is free text.
FORMATS = {
    "Date": "today first_depart last_return first_day last_day depart_date return_date start",
    "Timestamp": "generated_at observed_at checked_at run_id started_at finished_at last_ok_at last_run_at "
    "last_counting_run_at due_from",
    "LocalTime": "departs arrives",
    "Color": "color provisional_color",
    "ISO2": "iso2 located_in_iso2",
    "CityCode": "city code cities",
    "IATA": "from to airports",
    "StopAirport": "stops",
    "BookingLink": "booking_link",
    "SlotId": "slot SlotInfo.id",
    "TripKey": "key",
    "WindowId": "break_id CalendarWindow.id",
}
FORMAT_OF = {member: name for name, members in FORMATS.items() for member in members.split()}
# The members with one decimal (§9.4) and the coordinates; every other number is an integer.
DECIMAL_MEMBERS = frozenset(
    "lat lon drop_pct deal_score provisional_value_score alert_min_drop_pct clamp_pct baseline_maturity_pct "
    "distance_km median p25 loop_seconds median_age_hours duration_s".split()
)


# ---- the TypeScript block of §9 --------------------------------------------------------------------------
class Interface(NamedTuple):
    extends: str | None
    members: dict[str, str]  # its own members: name to TS type


@dataclass(frozen=True)
class Block:
    unions: dict[str, list[str]]
    interfaces: dict[str, Interface]

    def members(self, name: str) -> dict[str, str]:
        """The members of an interface, those of the interface it extends first."""
        interface = self.interfaces[name]
        inherited = self.members(interface.extends) if interface.extends else {}
        return {**inherited, **interface.members}

    def reached(self, root: str) -> set[str]:
        """The unions and interfaces that `root` uses or extends, directly or through other interfaces."""
        found: set[str] = set()
        todo = [root]
        while todo:
            name = todo.pop()
            types = _STRING_LITERAL.sub("", " ".join(self.members(name).values()))
            for word in {*re.findall(r"\w+", types), self.interfaces[name].extends} - found:
                if word in self.unions:
                    found.add(word)
                elif word in self.interfaces:
                    found.add(word)
                    todo.append(word)
        return found


_COMMENT = re.compile(r"/\*.*?\*/|//[^\n]*", re.S)
_UNION = re.compile(r"export type (\w+) = ([^;]+);")
_INTERFACE = re.compile(r"export interface (\w+)(?: extends (\w+))? \{([^{}]*)\}")
_STRING_LITERAL = re.compile(r'"[^"]*"')


def _split(text: str, separators: str) -> list[str]:
    """`text` cut at the separators that are outside every bracket, stripped, without empty pieces."""
    pieces = [""]
    depth = 0
    for char in text:
        depth += (char in "([{<") - (char in ")]}>")
        if depth == 0 and char in separators:
            pieces.append("")
        else:
            pieces[-1] += char
    return [piece.strip() for piece in pieces if piece.strip()]


def ts_block() -> str:
    """The lines of the only ts block below the heading of §9 in ARCHITECTURE.md, without its fences."""
    text = ARCHITECTURE.read_bytes().decode("utf-8")
    sections = re.findall(r"^## 9\..*?(?=^## |\Z)", text, flags=re.M | re.S)
    assert len(sections) == 1, "ARCHITECTURE.md needs one heading '## 9.'"
    blocks = re.findall(r"^```ts\n(.*?)^```$", sections[0], flags=re.M | re.S)
    assert len(blocks) == 1, "ARCHITECTURE.md §9 needs one ts block"
    return blocks[0]


@functools.cache
def block() -> Block:
    """The block, parsed as §9.7 describes: comments removed, members separated by `;` or a line break."""
    source = _COMMENT.sub("", ts_block())
    unions: dict[str, list[str]] = {}
    for name, values in _UNION.findall(source):
        literals = [value.strip() for value in values.split("|")]
        assert all(_STRING_LITERAL.fullmatch(literal) for literal in literals), name
        unions[name] = [literal[1:-1] for literal in literals]
    interfaces: dict[str, Interface] = {}
    for name, extends, body in _INTERFACE.findall(source):
        members: dict[str, str] = {}
        for piece in _split(body, ";\n"):
            member, colon, ts_type = piece.partition(":")
            assert colon and re.fullmatch(r"\w+", member), f"{name}: {piece}"
            members[member] = ts_type.strip()
        interfaces[name] = Interface(extends or None, members)
    rest = _INTERFACE.sub("", _UNION.sub("", source)).strip()
    assert not rest, f"text that is neither a union nor an interface: {rest[:80]}"
    return Block(unions, interfaces)


# ---- schemas and documents -------------------------------------------------------------------------------
@functools.cache
def load_schema(name: str) -> dict[str, Any]:
    schema: dict[str, Any] = json.loads((SCHEMAS_DIR / f"{name}.schema.json").read_text(encoding="utf-8"))
    return schema


@functools.cache
def _validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(load_schema(name))


def errors(name: str, doc: Any) -> list[str]:
    """The first validation errors of `doc` against a schema, as `/path: message`."""
    found = itertools.islice(_validator(name).iter_errors(doc), 5)
    return [f"/{'/'.join(map(str, error.absolute_path))}: {error.message}" for error in found]


def _node_validator(name: str, node: Mapping[str, Any]) -> Draft202012Validator:
    """A validator for one node of a schema, which can use the definitions of that schema."""
    return Draft202012Validator({"$defs": load_schema(name)["$defs"], **node})


def _objects(node: Any, pointer: str = "") -> Iterator[tuple[str, dict[str, Any]]]:
    """Every JSON object in `node` with its JSON pointer."""
    if isinstance(node, dict):
        yield pointer, node
        for key, value in node.items():
            yield from _objects(value, f"{pointer}/{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            yield from _objects(value, f"{pointer}/{i}")


def _at(doc: Any, pointer: str) -> Any:
    for key in pointer.split("/")[1:]:
        doc = doc[int(key)] if isinstance(doc, list) else doc[key]
    return doc


def _changed(doc: Any, pointer: str, value: Any) -> Any:
    """A copy of `doc` with `value` at the pointer. A function gives the value from the document."""
    doc = copy.deepcopy(doc)
    parent, _, name = pointer.rpartition("/")
    holder = _at(doc, parent)
    holder[int(name) if isinstance(holder, list) else name] = copy.deepcopy(value(doc)) if callable(value) else value
    return doc


# ---- the schemas mirror the block ------------------------------------------------------------------------
def _check_interface(name: str, node: dict[str, Any], pointer: str, open_maps: set[str]) -> None:
    members = block().members(name)
    assert node.get("type") == "object" and node.get("additionalProperties") is False, pointer
    assert set(node.get("properties", ())) == set(members), pointer
    assert sorted(node.get("required", ())) == sorted(members), pointer
    for member, ts_type in members.items():
        where = f"{pointer}/properties/{member}"
        _check_type(ts_type, node["properties"][member], (name, member), where, open_maps)


def _check_type(
    ts_type: str, node: dict[str, Any], member: tuple[str, str], pointer: str, open_maps: set[str]
) -> None:
    """Assert that `node` is what §9.6 makes of the TS type `ts_type` of a member (interface, name). It may hold more
    limits than the type. The open maps are added to `open_maps`."""
    parts = _split(ts_type, "|")
    if "null" in parts:
        assert len(node.get("anyOf", ())) == 2 and node["anyOf"][1] == {"type": "null"}, pointer
        parts.remove("null")
        node, pointer = node["anyOf"][0], f"{pointer}/anyOf/0"
    if len(parts) > 1 and all(_STRING_LITERAL.fullmatch(part) for part in parts):
        assert node == {"type": "string", "enum": [part[1:-1] for part in parts]}, pointer
        return
    if len(parts) > 1:
        assert list(node) == ["anyOf"] and len(node["anyOf"]) == len(parts), pointer
        for i, (part, sub) in enumerate(zip(parts, node["anyOf"], strict=True)):
            _check_type(part, sub, member, f"{pointer}/anyOf/{i}", open_maps)
        return
    (ts,) = parts
    if ts.isdigit():
        assert node == {"const": int(ts)}, pointer
    elif ts == "string":
        fmt = FORMAT_OF.get(".".join(member)) or FORMAT_OF.get(member[1])
        assert node == {"$ref": f"#/$defs/{fmt}"} if fmt else node.get("type") == "string", pointer
    elif ts == "boolean":
        assert node == {"type": "boolean"}, pointer
    elif ts == "number" and member[1] in DECIMAL_MEMBERS:
        assert node.get("type") == "number", pointer
    elif ts == "number":
        assert node.get("type") == "integer" and node.get("minimum", -1) >= 0, pointer
    elif ts.endswith("[]"):
        item = ts[:-2].removeprefix("(").removesuffix(")")
        assert node.get("type") == "array", pointer
        _check_type(item, node["items"], member, f"{pointer}/items", open_maps)
        for i, prefix in enumerate(node.get("prefixItems", [])):
            _check_type(item.removesuffix(" | null"), prefix, member, f"{pointer}/prefixItems/{i}", open_maps)
    elif match := re.fullmatch(r"Record<string, (.+)>", ts):
        assert node.get("type") == "object" and set(node) == {"type", "propertyNames", "additionalProperties"}, pointer
        open_maps.add(pointer)
        _check_type(match[1], node["additionalProperties"], member, f"{pointer}/additionalProperties", open_maps)
    else:
        assert ts in block().unions or ts in block().interfaces, f"{pointer}: unknown type {ts}"
        assert node == {"$ref": f"#/$defs/{ts}"}, pointer


def test_bundles_ts_is_a_header_comment_an_empty_line_and_the_block() -> None:
    header, empty_line, rest = BUNDLES_TS.read_bytes().decode("utf-8").partition("\n\n")
    assert empty_line
    assert re.fullmatch(r"/\*(?:(?!\*/).)*\*/", header, flags=re.S), header
    assert rest == ts_block()


def test_the_parse_reads_one_line_and_multi_line_interfaces_alike() -> None:
    parsed = block()
    assert parsed.interfaces["LatLon"] == Interface(None, {"lat": "number", "lon": "number"})
    assert parsed.interfaces["Health"] == Interface(None, {"status": "HealthStatus", "reasons": "string[]"})
    assert parsed.interfaces["GlobeArc"] == Interface("TripRef", {"is_city_best": "boolean"})
    assert parsed.members("GlobeArc") == {**parsed.members("TripRef"), "is_city_best": "boolean"}
    assert (parsed.interfaces["LookupStats"].extends, parsed.interfaces["Freshness"].extends) == (
        "OutcomeCounts",
        "FreshnessCounts",
    )
    assert list(parsed.members("TripRef"))[:3] == ["key", "slot", "trip"]
    assert parsed.members("TripRef")["status"] == '"VERIFIED" | "WARMING_UP"'
    assert parsed.members("Sparkline")["values"] == "(number | null)[]"
    assert parsed.members("SummarySettings")["home_areas"] == "OriginCode[][]"
    assert parsed.members("RunRecord")["stages"] == "Record<string, Record<string, number | boolean>>"


@pytest.mark.parametrize("name", ROOTS)
def test_a_schema_is_draft_2020_12_with_its_id(name: str) -> None:
    schema = load_schema(name)
    Draft202012Validator.check_schema(schema)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["$id"] == f"https://skywatch.invalid/schemas/{name}.schema.json"


@pytest.mark.parametrize("name", ROOTS)
def test_a_schema_mirrors_every_interface_and_union_it_reaches(name: str) -> None:
    schema = load_schema(name)
    defs = schema["$defs"]
    reached = block().reached(ROOTS[name])
    assert set(defs) - set(FORMATS) == reached
    unused = {f"#/$defs/{key}" for key in defs} - {node.get("$ref") for _, node in _objects(schema)}
    assert unused <= {f"#/$defs/{interface.extends}" for interface in block().interfaces.values()}
    open_maps: set[str] = set()
    _check_interface(ROOTS[name], schema, "", open_maps)
    for key in reached:
        if key in block().unions:
            assert defs[key] == {"type": "string", "enum": block().unions[key]}, key
        else:
            _check_interface(key, defs[key], f"/$defs/{key}", open_maps)
    assert open_maps == OPEN_MAPS[name]


def test_every_type_and_every_format_is_in_a_schema() -> None:
    covered = set(ROOTS.values()).union(*(load_schema(name)["$defs"] for name in ROOTS))
    assert covered == {*block().unions, *block().interfaces, *FORMATS}


def test_shared_definitions_are_identical() -> None:
    for first, second in itertools.combinations(ROOTS, 2):
        a, b = load_schema(first)["$defs"], load_schema(second)["$defs"]
        shared = a.keys() & b.keys()
        assert "Mode" in shared
        assert {key: a[key] for key in shared} == {key: b[key] for key in shared}, (first, second)


def test_the_enums_equal_the_python_sources() -> None:
    same_name = (
        "RunMode", "TripType", "TripStatus", "NoDataReason", "DealTier", "NationCoverage", "FareSource",
        "HealthStatus", "ProviderStatus", "StopReason",
    )
    expected = {name: get_args(getattr(models, name)) for name in same_name}
    expected["Mode"] = get_args(models.BundleMode)
    expected["Weekday"] = WEEKDAY_NAMES
    expected["OriginCode"] = tuple(yaml.safe_load(SETTINGS_PATH.read_text(encoding="utf-8"))["origins"])
    # The test above compares the enums of the schemas with the unions of the block.
    assert block().unions == {name: list(values) for name, values in expected.items()}
    assert models.TRIP_TYPES == expected["TripType"]


def test_the_keys_of_the_open_maps() -> None:
    schema = load_schema("telemetry")
    slots = ["long_weekend", "break_8@spring-2027", "break_11@postgrad-2027"]
    no_slots = ["break_9@spring-2027", "long_weekend@spring-2027", "break_8@Spring", "break_8@", "REK:long_weekend"]
    for pointer in OPEN_MAPS["telemetry"]:
        names = _node_validator("telemetry", _at(schema, pointer)["propertyNames"])
        good = slots if pointer.endswith("by_slot") else ["kiwi", "lookups", "trips_checked", "x1"]
        bad = no_slots if pointer.endswith("by_slot") else ["Kiwi", "1x", "a-b", "", "_x", "trips checked"]
        assert [key for key in good + bad if names.is_valid(key)] == good, pointer


def _check_overlay(properties: Mapping[str, Any], interface: str) -> None:
    members = block().members(interface)
    for member, rule in properties.items():
        assert member in members, (interface, member)
        if "properties" in rule:
            _check_overlay(rule["properties"], members[member])


@pytest.mark.parametrize("name", ROOTS)
def test_only_the_interfaces_with_a_status_have_rules_and_they_name_real_members(name: str) -> None:
    defs = load_schema(name)["$defs"]
    assert "allOf" not in load_schema(name)
    assert {key for key, node in defs.items() if "allOf" in node} == OVERLAID & defs.keys()
    for interface in OVERLAID & defs.keys():
        for rule in defs[interface]["allOf"]:
            assert {"if", "then"} <= set(rule) <= {"if", "then", "else"}, interface
            for part in rule.values():
                _check_overlay(part["properties"], interface)
    if "GlobeArc" in defs:
        assert defs["GlobeArc"]["allOf"] == defs["TripRef"]["allOf"]


FORMAT_CASES: dict[str, tuple[list[str], list[str]]] = {
    "Date": (["2026-12-08", "2027-02-28"], ["2026-12-8", "2026-13-01", "2026-12-32", "2026-12-08T07:17", "20261208"]),
    "Timestamp": (
        ["2026-12-08T07:17:42Z", "2027-01-20T16:00:00Z"],
        ["2026-12-08T07:17:42", "2026-12-08T07:17:42+00:00", "2026-12-08T24:00:00Z", "2026-12-08T07:17:42.5Z"],
    ),
    "LocalTime": (
        ["2027-06-03T23:10", "2027-06-03T00:00"],
        ["2027-06-03T23:10Z", "2027-06-03T23:10:00", "2027-06-03 23:10", "2027-06-03T24:00", "2027-06-03T23:60"],
    ),
    "Color": (["#00E676", "#475569"], ["#00e676", "#0E6", "00E676", "#00E6766"]),
    "ISO2": (["IS", "TV"], ["is", "ISL", "I"]),
    "CityCode": (["REK", "TYO", "B2B"], ["rek", "RE", "REKK", "RE-"]),
    "IATA": (["KEF", "RKV"], ["kef", "KE", "KEFL", "KEF/RKV"]),
    "StopAirport": (
        ["BOS", "LGW/LHR", "K3F"],
        ["bos", "BO", "BOSX", "", "LGW/", "/LHR", "LGW-LHR", "LGW / LHR", "LGW/LHR/STN"],
    ),
    "BookingLink": (
        ["https://kiwi.com/u/abc123", "https://www.kiwi.com/en/booking?token=a%20b&x=1"],
        ["http://kiwi.com/u/a", "https://example.com/u/a", "https://kiwi.com.example.com/u/a", "https://kiwi.com",
         "https://example.com/https://kiwi.com/u/a", "https://kiwi.com/u/a b", "https://kiwi.com/u/\u00e9", "kiwi.com/u/a", ""],
    ),
    "SlotId": (
        ["long_weekend", "break_8@spring-2027", "break_11@postgrad-2027"],
        ["break_9@spring-2027", "long_weekend@spring-2027", "break_8", "break_8@Spring", "Long_weekend"],
    ),
    "TripKey": (
        ["REK:long_weekend", "TYO:break_11@spring-2027"],
        ["rek:long_weekend", "REK:", "REK:break_8", "REK-long_weekend", "REYK:long_weekend"],
    ),
    "WindowId": (["spring-2027", "fall-finals-2026"], ["Spring-2027", "spring_2027", "", "spring 2027"]),
}


@pytest.mark.parametrize("fmt", FORMATS)
def test_a_format_takes_its_texts_and_no_others(fmt: str) -> None:
    holder = next(name for name in ROOTS if fmt in load_schema(name)["$defs"])
    check = _node_validator(holder, {"$ref": f"#/$defs/{fmt}"})
    good, bad = FORMAT_CASES[fmt]
    assert [value for value in good + bad if check.is_valid(value)] == good


# ---- the files of whole runs -----------------------------------------------------------------------------
class Files(NamedTuple):
    """The bundles in one directory."""

    summary: dict[str, Any]
    telemetry: dict[str, Any]
    nations: dict[str, dict[str, Any]]  # by ISO2

    def cities(self) -> list[dict[str, Any]]:
        return [city for nation in self.nations.values() for city in nation["cities"]]

    def trips(self) -> list[dict[str, Any]]:
        return [trip for city in self.cities() for trip in city["trips"]]


def _files(web: Path) -> Files:
    docs = {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in sorted(web.rglob("*.json"))}
    return Files(docs.pop("summary"), docs.pop("telemetry"), docs)


def _scenario(base: Path) -> None:
    result = small_scenario(base / "data")
    doc = telemetry_doc_fixture()
    export_bundles(make_settings(), small_catalog(), result, doc, out_dir=base / "web", mode="live", now=NOW)


def _mock_run(base: Path) -> None:
    args = ["--mock-api", "--now", "2026-12-08T07:17:42Z"]
    args += ["--data-dir", str(base / "data"), "--web-data-dir", str(base / "web")]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(run, "load_validated_catalog", lambda _settings: small_catalog())
        assert run.cli(args, env={}).exit_code == 0


def _demo_run(base: Path) -> None:
    seed_demo(make_settings(), small_catalog(), now=NOW, data_dir=base / "data", web_out=base / "web", days=4)


def _late_run(base: Path, **trips: Any) -> None:
    settings = make_settings({"trips": trips})
    result = synthetic_result(small_catalog(), run_day="2027-08-02", settings=settings)
    now = datetime.fromisoformat("2027-08-02T07:17:42+00:00")
    doc = {**telemetry_doc_fixture(), "freshness": None}
    export_bundles(settings, small_catalog(), result, doc, out_dir=base / "web", mode="live", now=now)


RUNS: dict[str, Callable[[Path], None]] = {
    "live": _scenario,
    "mock": _mock_run,
    "demo": _demo_run,
    "after-the-breaks": _late_run,
    "no-active-slot": functools.partial(_late_run, long_weekend={"enabled": False}),
}


@pytest.fixture(scope="module")
def exported(tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], Files]:
    """The files of a run of RUNS; every run happens once."""

    @functools.cache
    def files(case: str) -> Files:
        base = tmp_path_factory.mktemp(case)
        RUNS[case](base)
        return _files(base / "web")

    return files


@pytest.mark.parametrize("case", RUNS)
def test_every_file_of_a_run_is_valid(exported: Callable[[str], Files], case: str) -> None:
    files = exported(case)
    assert list(files.nations) == ["IS", "JP", "MC", "PE", "TV"]
    assert errors("summary", files.summary) == []
    assert errors("telemetry", files.telemetry) == []
    assert {iso2: found for iso2, doc in files.nations.items() if (found := errors("nation", doc))} == {}


def test_the_runs_cover_every_status_reason_mode_and_empty_case(exported: Callable[[str], Files]) -> None:
    trips = exported("live").trips()
    assert {trip["status"] for trip in trips} == set(get_args(models.TripStatus))
    assert {trip["no_data_reason"] for trip in trips} == {None, *get_args(models.NoDataReason)}
    assert exported("live").nations["TV"]["nation"]["trips_with_fares"] == 0
    for mode, source in (("live", "kiwi"), ("mock", "mock"), ("demo", "demo")):
        files = exported(mode)
        assert files.summary["mode"] == files.telemetry["mode"] == mode
        assert {trip["fare"]["source"] for trip in files.trips() if trip["fare"]} == {source}
    assert {bool(city["trips"]) for city in exported("after-the-breaks").cities()} == {True, False}
    assert exported("no-active-slot").summary["calendar"]["slots"] == exported("no-active-slot").trips() == []


# ---- telemetry documents ---------------------------------------------------------------------------------
class HealthRow(NamedTuple):
    """A run of one row of §15: its searches by outcome and what run.py reports about it."""

    health: HealthStatus
    provider: ProviderStatus
    stop_reason: StopReason | None
    outcomes: tuple[tuple[Outcome, int], ...] = ()
    error: str | None = None
    failed: str | None = None


HEALTH_ROWS = {
    "healthy": HealthRow("HEALTHY", "ok", "all_checked", (("found", 3), ("empty", 2), ("invalid", 1), ("error", 1))),
    "1-internal-error": HealthRow("ERROR", "error", None, error="internal error: x", failed="internal error: x"),
    "2-blocked": HealthRow("DEGRADED", "blocked", "http_block", (("found", 2),), error="HTTP 403 from the source"),
    "3-error-streak": HealthRow("DEGRADED", "error", "error_streak", (("error", 5),), error="HTTP 502"),
    "4-no-price": HealthRow("DEGRADED", "ok", "request_budget", (("empty", 10),)),
    "5-half-failed": HealthRow("DEGRADED", "ok", "time_budget", (("found", 5), ("invalid", 3), ("error", 2))),
}


def _finalized(
    row: HealthRow, *, previous: dict[str, Any] | None = None, mode: RunMode = "live", start: datetime = NOW,
    notes: int = 0,
) -> dict[str, Any]:
    """The document that TelemetryRecorder.finalize returns for a run of this row."""
    recorder = TelemetryRecorder(make_settings(), previous=previous, started_at=start, mode=mode)
    outcomes = [outcome for outcome, count in row.outcomes for _ in range(count)]
    for seq, outcome in enumerate([None, None, *outcomes], start=1):  # two requests open the session
        status = None if outcome == "error" else 200
        text = "no response" if outcome == "error" else None
        recorder.record_lookup(
            LookupRecord(seq, "kiwi", "REK:long_weekend", "", False, outcome, None, status, 900, 0, 0, None, text)
        )
    recorder.set_provider_status("kiwi", row.provider, error=row.error)
    if row.failed is not None:
        recorder.mark_failed(row.failed)
    recorder.set_lookup_run(stop_reason=row.stop_reason, loop_seconds=9.25, trips_checked=5, trips_priced=3)
    recorder.add_stage("lookups", requests=len(outcomes) + 2, trips_checked=5, trips_priced=3)
    for i in range(notes):
        recorder.note(f"note {i}: " + "x" * 400)
    return recorder.finalize(
        finished_at=start + timedelta(seconds=11), deals_found=0, alerts_sent=0,
        coverage=telemetry_doc_fixture()["coverage"], baseline_maturity_pct=33.35,
    )


@pytest.mark.parametrize("first", [True, False], ids=["first-run", "later-run"])
@pytest.mark.parametrize("row", HEALTH_ROWS.values(), ids=HEALTH_ROWS)
def test_the_document_of_every_health_row_is_valid(row: HealthRow, first: bool) -> None:
    doc = _finalized(row, previous=None if first else telemetry_doc_fixture(), start=NOW + timedelta(hours=6))
    assert (doc["health"]["status"], len(doc["runs"])) == (row.health, 1 if first else 2)
    assert (doc["providers"]["kiwi"]["status"], doc["lookups"]["stop_reason"]) == (row.provider, row.stop_reason)
    assert (doc["freshness"] is None) == first  # carried over from the run before
    assert errors("telemetry", doc) == []


@pytest.mark.parametrize("mode", get_args(RunMode))
def test_the_document_of_every_run_mode_is_valid(mode: RunMode) -> None:
    doc = _finalized(HEALTH_ROWS["healthy"], mode=mode)
    assert doc["current"]["mode"] == mode
    assert errors("telemetry", doc) == []


def test_a_document_with_the_most_runs_and_notes_is_valid() -> None:
    doc: dict[str, Any] | None = None
    for i in range(61):
        doc = _finalized(HEALTH_ROWS["healthy"], previous=doc, start=NOW + timedelta(hours=6 * i), notes=45)
    assert doc is not None
    notes = doc["current"]["notes"]
    assert (len(doc["runs"]), len(notes), len(notes[0])) == (60, 40, 300)
    assert errors("telemetry", doc) == []


# ---- changed documents -----------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def documents(exported: Callable[[str], Files]) -> dict[str, tuple[str, dict[str, Any]]]:
    """Valid documents to change: (schema, document) by a short name. Do not change them in place."""
    live = exported("live")
    nations = {iso2: ("nation", live.nations[iso2]) for iso2 in ("IS", "PE", "TV")}
    return {"summary": ("summary", live.summary), "telemetry": ("telemetry", live.telemetry), **nations}


@pytest.mark.parametrize("which", ["summary", "IS", "PE", "TV", "telemetry"])
def test_an_extra_a_missing_or_a_mistyped_member_is_refused_at_every_level(
    documents: dict[str, tuple[str, dict[str, Any]]], which: str
) -> None:
    name, doc = documents[which]
    open_maps = re.compile(r".*/(providers|by_provider|stages|stages/\w+|by_slot)")
    shapes: set[tuple[str, ...]] = set()
    for pointer, node in _objects(doc):
        shape = tuple(sorted(node))
        if shape in shapes or open_maps.fullmatch(pointer):
            continue
        shapes.add(shape)
        assert errors(name, _changed(doc, f"{pointer}/unexpected", None)), pointer
        for member in node:
            missing = copy.deepcopy(doc)
            del _at(missing, pointer)[member]
            assert errors(name, missing), f"{pointer}/{member}"
            assert errors(name, _changed(doc, f"{pointer}/{member}", {"no member": 0})), f"{pointer}/{member}"
    assert len(shapes) >= 6


def _items(pointer: str, count: int) -> Callable[[Any], Any]:
    """The first `count` items of a list of the document, from the start again when it is shorter."""
    return lambda doc: list(itertools.islice(itertools.cycle(_at(doc, pointer)), count))


def _member(pointer: str) -> Callable[[Any], Any]:
    return lambda doc: _at(doc, pointer)


TRIP = "/cities/0/trips/0"  # VERIFIED in the file of Iceland, WARMING_UP in the file of Peru
NOT_CHECKED, NO_ITINERARY, STALE = "/cities/0/trips/1", "/cities/0/trips/2", "/cities/0/trips/3"  # of Iceland
WARMING_ARC, VERIFIED_ARC = "/globe/arcs/0", "/globe/arcs/1"
WRONG: list[tuple[str, str, Any]] = [
    ("summary", "/schema_version", 1),
    ("IS", "/schema_version", 1),
    ("telemetry", "/schema_version", 1),
    ("summary", "/mode", "dry_run"),
    ("IS", "/mode", "dry_run"),
    ("telemetry", "/mode", "dry_run"),
    ("summary", "/generated_at", "2027-01-20T16:17:12+00:00"),
    # settings
    ("summary", "/settings/origins", ["LGA"]),
    ("summary", "/settings/home_areas", []),
    ("summary", "/settings/home_areas", [["EWR", "JFK"], []]),
    ("summary", "/settings/home_areas", [["EWR", "LGA"]]),
    ("summary", "/settings/home_areas", ["EWR"]),
    ("summary", "/settings/first_day_from_hour", 24),
    ("summary", "/settings/first_day_from_hour", 5.5),
    ("summary", "/settings/searches_per_scrape", 0),
    ("summary", "/origins/0/class_day_from_hour", 24),
    ("summary", "/origins/0/class_day_from_hour", 16.5),
    # calendar
    ("summary", "/calendar/note", ""),
    ("summary", "/calendar/note", "x" * 301),
    ("summary", "/calendar/trip_types", _items("/calendar/trip_types", 2)),
    ("summary", "/calendar/trip_types", _items("/calendar/trip_types", 4)),
    ("summary", "/calendar/trip_types/0/depart_weekday", "THURSDAY"),
    ("summary", "/calendar/slots/0/options", 0),
    ("summary", "/calendar/slots/0/id", "break_9@spring-2027"),
    ("summary", "/calendar/breaks/0/id", "Spring 2027"),
    ("summary", "/calendar/terms/0/id", "Spring 2027"),
    # references and arcs
    ("summary", "/stats/cheapest/status", "NO_DATA"),
    ("summary", "/stats/cheapest/origin", "LGA"),
    ("summary", "/stats/cheapest/origin", None),
    ("summary", "/stats/cheapest/stops", -1),
    ("summary", "/stats/best_deal/scores/deal_score", None),
    ("summary", "/nations/0/cheapest/scores/tier", "TYPICAL"),
    ("summary", "/nations/0/iso2", "pe"),
    ("summary", f"{VERIFIED_ARC}/scores/color", None),
    ("summary", f"{WARMING_ARC}/scores/deal_score", 50.0),
    ("summary", f"{WARMING_ARC}/scores/provisional_color", None),
    # cities
    ("IS", "/cities/0/code", "REYK"),
    ("IS", "/cities/0/airports", ["kef"]),
    ("IS", "/cities/0/lat", 91.0),
    ("IS", "/cities/0/lon", -180.1),
    ("IS", "/cities/0/eligible", ["long_weekend", "break_8", "break_11", "break_8"]),
    # a trip with a fare
    ("IS", f"{TRIP}/key", "rek:long_weekend"),
    ("IS", f"{TRIP}/slot", "break_9@spring-2027"),
    ("IS", f"{TRIP}/fare", None),
    ("IS", f"{TRIP}/no_data_reason", "stale"),
    ("IS", f"{TRIP}/checked_at", None),
    ("IS", f"{TRIP}/baseline", None),
    ("IS", f"{TRIP}/baseline/sample_days", 0),
    ("IS", f"{TRIP}/scores/deal_score", None),
    ("IS", f"{TRIP}/scores/deal_score", 100.1),
    ("IS", f"{TRIP}/scores/tier", "BARGAIN"),
    ("IS", f"{TRIP}/scores/color", "#a3e635"),
    ("IS", f"{TRIP}/alternatives", _items(f"{TRIP}/alternatives", 5)),
    ("IS", f"{TRIP}/alternatives/0/origin", "LGA"),
    ("IS", f"{TRIP}/alternatives/0/booking_link", "https://example.com/u/a"),
    ("IS", f"{TRIP}/sparkline/values", []),
    ("IS", f"{TRIP}/sparkline/values", [None, 338]),
    ("IS", f"{TRIP}/sparkline/values", [338] * 61),
    ("PE", f"{TRIP}/fare", None),
    ("PE", f"{TRIP}/checked_at", None),
    ("PE", f"{TRIP}/no_data_reason", "stale"),
    ("PE", f"{TRIP}/scores/drop_pct", 5.0),
    ("PE", f"{TRIP}/scores/tier", "TYPICAL"),
    ("PE", f"{TRIP}/scores/provisional_value_score", None),
    # its fare
    ("IS", f"{TRIP}/fare/price_usd", -1),
    ("IS", f"{TRIP}/fare/price_usd", 338.5),
    ("IS", f"{TRIP}/fare/source", "cache"),
    ("IS", f"{TRIP}/fare/depart_date", "2027-6-3"),
    ("IS", f"{TRIP}/fare/outbound", None),
    ("IS", f"{TRIP}/fare/outbound/from", "jfk"),
    ("IS", f"{TRIP}/fare/outbound/departs", "2027-06-03T23:10:00Z"),
    ("IS", f"{TRIP}/fare/outbound/minutes", 0),
    ("IS", f"{TRIP}/fare/inbound/minutes", 0),
    ("IS", f"{TRIP}/fare/outbound/stops", ["KE"]),
    ("IS", f"{TRIP}/fare/outbound/stops", ["LGW-LHR"]),
    ("IS", f"{TRIP}/fare/inbound/stops", ["BOS", "LGW/LHR/STN"]),
    ("IS", f"{TRIP}/fare/inbound/stops", None),
    ("IS", f"{TRIP}/fare/outbound/airlines", [""]),
    ("IS", f"{TRIP}/fare/outbound/airlines", ["Icelandair", "Icelandair"]),
    ("IS", f"{TRIP}/fare/bags/cabin_bag", None),
    ("IS", f"{TRIP}/fare/bags/checked_bag", -1),
    ("IS", f"{TRIP}/fare/booking_link", "https://example.com/u/abc123"),
    ("IS", f"{TRIP}/fare/booking_link", ""),
    ("IS", f"{TRIP}/fare/google_flights_link", "https://example.com/flights?tfs=CBwQ&hl=en&gl=us&curr=USD"),
    # a trip without a fare
    ("IS", f"{NOT_CHECKED}/fare", _member(f"{TRIP}/fare")),
    ("IS", f"{NOT_CHECKED}/no_data_reason", None),
    ("IS", f"{NOT_CHECKED}/no_data_reason", "no_flights"),
    ("IS", f"{NOT_CHECKED}/checked_at", "2027-01-20T16:17:12Z"),
    ("IS", f"{NOT_CHECKED}/alternatives", _items(f"{TRIP}/alternatives", 1)),
    ("IS", f"{NOT_CHECKED}/baseline", _member(f"{TRIP}/baseline")),
    ("IS", f"{NOT_CHECKED}/scores", _member(f"{TRIP}/scores")),
    ("IS", f"{NOT_CHECKED}/scores/provisional_value_score", 50.0),
    ("IS", f"{NOT_CHECKED}/is_best", True),
    ("IS", f"{NO_ITINERARY}/checked_at", None),
    ("IS", f"{STALE}/checked_at", None),
    # telemetry
    ("telemetry", "/runs", []),
    ("telemetry", "/runs", _items("/runs", 61)),
    ("telemetry", "/health/status", "OK"),
    ("telemetry", "/schedule/last_run_at", "2027-01-20 16:17:12"),
    ("telemetry", "/providers/kiwi/status", "fine"),
    ("telemetry", "/current/mode", "replay"),
    ("telemetry", "/current/notes", ["note"] * 41),
    ("telemetry", "/current/notes", ["x" * 301]),
    ("telemetry", "/current/stages/lookups/requests", 1.5),
    ("telemetry", "/current/stages/lookups/requests", "27"),
    ("telemetry", "/current/latency_ms/avg", 7712.5),
    ("telemetry", "/lookups/stop_reason", "gave_up"),
    ("telemetry", "/lookups/loop_seconds", -0.1),
    ("telemetry", "/freshness/median_age_hours", -1.0),
]
RIGHT: list[tuple[str, str, Any]] = [
    ("summary", "/settings/home_areas", [["BWI"]]),
    ("summary", "/settings/first_day_from_hour", 0),
    ("summary", "/settings/first_day_from_hour", 23),
    ("summary", "/settings/searches_per_scrape", 1),
    ("summary", "/origins/0/class_day_from_hour", 0),
    ("summary", "/origins/5/class_day_from_hour", None),
    ("summary", "/calendar/terms", []),
    ("summary", "/settings/alert_min_drop_pct", 12.5),
    ("summary", "/calendar/note", None),
    ("summary", "/calendar/note", "x" * 300),
    ("summary", "/calendar/slots", _items("/calendar/slots", 20)),
    ("IS", "/cities/0/trips", _items("/cities/0/trips", 20)),
    ("IS", f"{TRIP}/alternatives", []),
    ("IS", f"{TRIP}/sparkline/values", [338, *[None] * 58, 338]),
    ("IS", f"{TRIP}/fare/bags", None),
    ("IS", f"{TRIP}/fare/booking_link", "https://kiwi.com/u/abc123"),
    ("IS", f"{TRIP}/fare/outbound/minutes", 1),
    ("IS", f"{TRIP}/fare/outbound/stops", ["BOS", "LGW/LHR"]),
    ("IS", f"{TRIP}/fare/outbound/airlines", []),
    ("telemetry", "/freshness", None),
    ("telemetry", "/runs", _items("/runs", 60)),
    ("telemetry", "/lookups/stop_reason", None),
    ("telemetry", "/current/stages", {"export": {"written": 7, "late": False}}),
]


@pytest.mark.parametrize(("which", "pointer", "value"), WRONG)
def test_a_wrong_value_is_refused(
    documents: dict[str, tuple[str, dict[str, Any]]], which: str, pointer: str, value: Any
) -> None:
    name, doc = documents[which]
    _at(doc, pointer)  # a KeyError when the document has no such member
    assert errors(name, _changed(doc, pointer, value))


@pytest.mark.parametrize(("which", "pointer", "value"), RIGHT)
def test_a_value_at_its_limit_is_accepted(
    documents: dict[str, tuple[str, dict[str, Any]]], which: str, pointer: str, value: Any
) -> None:
    name, doc = documents[which]
    _at(doc, pointer)
    changed = _changed(doc, pointer, value)
    assert changed != doc
    assert errors(name, changed) == []
