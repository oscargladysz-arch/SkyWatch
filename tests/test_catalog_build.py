"""Registry builder (ARCHITECTURE.md §4): scripts/build_catalog.py and its committed outputs."""

from __future__ import annotations

import copy
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
import pytest

from scripts import build_catalog as bc
from skywatch.catalog import load_catalog
from skywatch.config import load_settings
from skywatch.jsonio import read_json
from skywatch.paths import AIRLINES_PATH, CITY_SELECTION_PATH, NATIONS_MASTER_PATH, ORIGINS_PATH, REFERENCE_DIR, TARGETS_PATH

REQUIRED_RESTRICTED = {"KP", "UA", "YE", "SY", "LY", "AF", "SD", "SS", "SO", "RU", "BY"}
GATEWAYS = {"MC": {"NCE": "FR"}, "AD": {"BCN": "ES", "TLS": "FR"}, "LI": {"ZRH": "CH"}, "SM": {"RMI": "IT", "BLQ": "IT"}}
LARGE = {"BR", "IN", "CN", "AU", "JP", "ZA", "RU", "ID"}


@pytest.fixture(scope="module")
def targets() -> dict[str, Any]:
    return read_json(TARGETS_PATH)


@pytest.fixture(scope="module")
def master() -> dict[str, Any]:
    return read_json(NATIONS_MASTER_PATH)


@pytest.fixture(scope="module")
def fallback() -> bc.Reference:
    return bc.load_fallback(REFERENCE_DIR)


@pytest.fixture(scope="module")
def inputs() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    return read_json(NATIONS_MASTER_PATH), read_json(ORIGINS_PATH), read_json(CITY_SELECTION_PATH)


def without_source(doc: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(doc)
    out["source"].pop("reference")
    return out


def offline_args(tmp_path: Path, *extra: str) -> list[str]:
    return ["--offline", "--targets-out", str(tmp_path / "targets.json"), "--airlines-out", str(tmp_path / "airlines.json"), *extra]


def reference_transport(extra: dict[str, list[dict[str, Any]]] | None = None, calls: list[str] | None = None) -> httpx.MockTransport:
    """Serve the committed subset (plus optional extra records) as raw Travelpayouts lists."""
    tables = {k: list(read_json(REFERENCE_DIR / f"{k}.json")["records"]) for k in bc.REFERENCE_KINDS}
    for kind, rows in (extra or {}).items():
        tables[kind] = tables[kind] + rows

    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request.url.path)
        kind = request.url.path.rsplit("/", 1)[-1].removesuffix(".json")
        assert request.url.host == "api.travelpayouts.com" and "X-Access-Token" not in request.headers  # public data
        return httpx.Response(200, json=tables[kind])

    return httpx.MockTransport(handler)


# ---- committed outputs ------------------------------------------------------------------------------
def test_committed_registry_shape(targets: dict[str, Any], master: dict[str, Any]) -> None:
    assert set(targets) == {"schema_version", "source", "counts", "origins", "nations"}
    assert targets["schema_version"] == 1
    assert targets["source"]["reference"] in ("travelpayouts", "fallback")
    assert targets["source"]["reference_digest"].startswith("sha256:") and len(targets["source"]["reference_digest"]) == 71
    nations = targets["nations"]
    assert [(n["iso2"], n["name"], n["region"], n["continent"]) for n in nations] == [
        (n["iso2"], n["name"], n["region"], n["continent"]) for n in master["nations"]
    ]
    cities = [c for n in nations for c in n["cities"]]
    assert targets["counts"] == {"nations": 167, "cities": len(cities), "origins": 6, "routes": len(cities) * 6}
    assert 300 <= len(cities) <= 360 and 1800 <= len(cities) * 6 <= 2200
    codes = [c["code"] for c in cities]
    assert len(set(codes)) == len(codes)
    airports = [a for c in cities for a in c["airports"]]
    assert len(set(airports)) == len(airports)
    assert not (set(airports) - set(codes)) & set(codes)  # no airport code shadows another city
    nation_keys = {"iso2", "name", "region", "continent", "centroid", "is_gateway", "gateway_note", "restricted", "restriction_note", "cities"}
    city_keys = {"code", "name", "lat", "lon", "airports", "tz", "is_gateway", "gateway_note", "located_in_iso2"}
    for n in nations:
        assert set(n) == nation_keys and 1 <= len(n["cities"]) <= 8
        assert -90 <= n["centroid"]["lat"] <= 90 and -180 <= n["centroid"]["lon"] <= 180
        for c in n["cities"]:
            assert set(c) == city_keys and c["airports"] and c["name"] and c["tz"]
            assert len(c["code"]) == 3 and c["code"].isupper()


def test_large_countries_get_several_hubs(targets: dict[str, Any]) -> None:
    by_iso = {n["iso2"]: n for n in targets["nations"]}
    for iso in LARGE:
        assert 5 <= len(by_iso[iso]["cities"]) <= 8, iso
    per_region = Counter(n["region"] for n in targets["nations"] for _ in n["cities"])
    assert all(v > 0 for v in per_region.values()) and len(per_region) == 15
    assert by_iso["JP"]["cities"][0]["code"] == "TYO" and by_iso["BR"]["cities"][0]["code"] == "SAO"
    assert by_iso["CN"]["cities"][0]["code"] == "BJS" and by_iso["KR"]["cities"][0]["code"] == "SEL"


def test_gateway_microstates(targets: dict[str, Any]) -> None:
    for n in targets["nations"]:
        if n["iso2"] in GATEWAYS:
            assert n["is_gateway"] and n["gateway_note"]
            assert {c["code"]: c["located_in_iso2"] for c in n["cities"]} == GATEWAYS[n["iso2"]]
            for c in n["cities"]:
                assert c["is_gateway"] and c["gateway_note"] and n["name"] in c["gateway_note"]
        else:
            assert not n["is_gateway"] and n["gateway_note"] is None
            for c in n["cities"]:
                assert not c["is_gateway"] and c["gateway_note"] is None and c["located_in_iso2"] == n["iso2"]


def test_restricted_nations_stay_listed(targets: dict[str, Any]) -> None:
    restricted = {n["iso2"]: n for n in targets["nations"] if n["restricted"]}
    assert REQUIRED_RESTRICTED <= set(restricted)
    for n in restricted.values():
        assert n["restriction_note"] and len(n["restriction_note"]) < 160 and n["cities"]
    for n in targets["nations"]:
        if not n["restricted"]:
            assert n["restriction_note"] is None


def test_scattered_island_centroids_sit_on_the_main_group(targets: dict[str, Any]) -> None:
    by_iso = {n["iso2"]: n["centroid"] for n in targets["nations"]}
    assert abs(by_iso["KI"]["lat"] - 1.4) < 1 and abs(by_iso["KI"]["lon"] - 173.0) < 1  # Tarawa
    assert abs(by_iso["FM"]["lat"] - 6.9) < 1 and abs(by_iso["FM"]["lon"] - 158.2) < 1  # Pohnpei
    assert abs(by_iso["TV"]["lon"] - 179.2) < 1


def test_runtime_loader_validates(targets: dict[str, Any]) -> None:
    catalog = load_catalog()
    catalog.validate(expected_origins=load_settings().origins)
    assert len(catalog.route_keys()) == targets["counts"]["routes"]
    assert catalog.city_for_code("NRT").code == "TYO" and catalog.city_for_code("KBP").code == "IEV"
    assert catalog.nation_for_city("NCE").iso2 == "MC"
    assert catalog.airline_name("UA") == "United Airlines"


def test_cities_and_airports_match_the_reference(targets: dict[str, Any], fallback: bc.Reference) -> None:
    for n in targets["nations"]:
        for c in n["cities"]:
            ref_city = fallback.cities[c["code"]]
            assert ref_city["country_code"] == c["located_in_iso2"] and ref_city["has_flightable_airport"]
            assert c["tz"] == ref_city["time_zone"]
            for a in c["airports"]:
                ref = fallback.airports[a]
                assert ref["city_code"] == c["code"] and ref["iata_type"] == "airport" and ref["flightable"]


def test_airlines_file(targets: dict[str, Any]) -> None:
    doc = read_json(AIRLINES_PATH)
    assert set(doc) == {"airlines", "schema_version"} and doc["schema_version"] == 1
    airlines = doc["airlines"]
    assert len(airlines) > 800
    assert all(re.fullmatch(r"[A-Z0-9]{2}", code) and name.strip() == name and name for code, name in airlines.items())
    assert {"AA", "DL", "UA", "B6", "TP"} <= set(airlines)


def test_committed_reference_subset_is_small(fallback: bc.Reference, inputs: tuple[dict, dict, dict]) -> None:
    master, origins, selection = inputs
    sizes = {k: (REFERENCE_DIR / f"{k}.json").stat().st_size for k in bc.REFERENCE_KINDS}
    assert sum(sizes.values()) < 300_000
    selected = {c["code"] for n in selection["nations"].values() for c in n["cities"]}
    assert selected <= set(fallback.cities)
    assert len(fallback.cities) <= len(selected) + 8  # + the origins' metro cities
    assert {"EWR", "JFK", "PHL", "IAD", "BWI", "DCA"} <= set(fallback.airports)
    assert {n["iso2"] for n in master["nations"]} | {"US"} <= set(fallback.countries)
    for table, kind in ((fallback.cities, "cities"), (fallback.airports, "airports"), (fallback.countries, "countries")):
        assert all(set(rec) == set(bc.KEEP_FIELDS[kind]) for rec in table.values())


# ---- builder behaviour ---------------------------------------------------------------------------------
def test_offline_build_is_deterministic_and_matches_committed(tmp_path: Path, targets: dict[str, Any]) -> None:
    calls: list[str] = []
    assert bc.main(offline_args(tmp_path), transport=reference_transport(calls=calls)) == 0
    assert calls == []  # --offline never touches the network
    first = (tmp_path / "targets.json").read_bytes()
    airlines = (tmp_path / "airlines.json").read_bytes()
    assert bc.main(offline_args(tmp_path)) == 0
    assert (tmp_path / "targets.json").read_bytes() == first
    built = json.loads(first)
    assert built["source"]["reference"] == "fallback"
    assert without_source(built) == without_source(targets)
    assert airlines == AIRLINES_PATH.read_bytes()
    assert b"generated_at" not in first and b"updated_at" not in first


def test_network_failure_falls_back(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    down = httpx.MockTransport(lambda r: httpx.Response(503))
    args = ["--targets-out", str(tmp_path / "t.json"), "--airlines-out", str(tmp_path / "a.json"), "--cache-dir", str(tmp_path / "cache")]
    assert bc.main(args, transport=down) == 0
    assert read_json(tmp_path / "t.json")["source"]["reference"] == "fallback"
    assert "using committed fallback" in capsys.readouterr().err


def test_network_build_uses_travelpayouts_and_same_digest(tmp_path: Path) -> None:
    junk = {
        "cities": [{"code": "ZZZ", "name": "Nowhere", "country_code": "FR", "time_zone": "Europe/Paris",
                    "coordinates": {"lat": 1, "lon": 2}, "has_flightable_airport": True, "cases": {"su": "x"}}],
        "airports": [{"code": "ZZA", "name": "Nowhere Intl", "city_code": "ZZZ", "country_code": "FR", "time_zone": "Europe/Paris",
                      "iata_type": "airport", "flightable": True, "coordinates": {"lat": 1, "lon": 2}}],
    }
    args = ["--targets-out", str(tmp_path / "t.json"), "--airlines-out", str(tmp_path / "a.json"), "--cache-dir", str(tmp_path / "cache")]
    assert bc.main(args, transport=reference_transport(extra=junk)) == 0
    online = read_json(tmp_path / "t.json")
    assert online["source"]["reference"] == "travelpayouts"
    assert sorted(p.name for p in (tmp_path / "cache").iterdir()) == ["airlines.json", "airports.json", "cities.json", "countries.json"]
    assert bc.main(offline_args(tmp_path / "off")) == 0
    offline = read_json(tmp_path / "off" / "targets.json")
    assert online["source"]["reference_digest"] == offline["source"]["reference_digest"]  # unused records don't matter
    assert without_source(online) == without_source(offline)


def test_refresh_reference_rewrites_the_subset(tmp_path: Path) -> None:
    ref_dir = tmp_path / "reference"
    args = ["--refresh-reference", "--reference-dir", str(ref_dir), "--cache-dir", str(tmp_path / "cache"),
            "--targets-out", str(tmp_path / "t.json"), "--airlines-out", str(tmp_path / "a.json")]
    assert bc.main(args, transport=reference_transport()) == 0
    for kind in bc.REFERENCE_KINDS:
        assert (ref_dir / f"{kind}.json").read_bytes() == (REFERENCE_DIR / f"{kind}.json").read_bytes()
    assert bc.main(offline_args(tmp_path / "o", "--reference-dir", str(ref_dir))) == 0


def test_refresh_requires_the_network(tmp_path: Path) -> None:
    down = httpx.MockTransport(lambda r: httpx.Response(500))
    args = ["--refresh-reference", "--reference-dir", str(tmp_path / "ref"), "--cache-dir", str(tmp_path / "cache"),
            "--targets-out", str(tmp_path / "t.json"), "--airlines-out", str(tmp_path / "a.json")]
    assert bc.main(args, transport=down) == 1
    assert not (tmp_path / "t.json").exists() and not (tmp_path / "ref").exists()


def test_check_mode(tmp_path: Path) -> None:
    assert bc.main(offline_args(tmp_path)) == 0
    assert bc.main(offline_args(tmp_path, "--check")) == 0
    # A network-built file with the same reference digest is not stale for an offline check.
    path = tmp_path / "targets.json"
    path.write_text(path.read_text().replace('"reference":"fallback"', '"reference":"travelpayouts"'))
    assert bc.main(offline_args(tmp_path, "--check")) == 0
    assert '"reference":"travelpayouts"' in path.read_text()  # --check writes nothing
    path.write_text("{}\n")
    assert bc.main(offline_args(tmp_path, "--check")) == 3


def test_flags_are_mutually_exclusive(tmp_path: Path) -> None:
    assert bc.main(offline_args(tmp_path, "--refresh-reference")) == 2


def test_invalid_selection_fails_without_writing(tmp_path: Path, inputs: tuple[dict, dict, dict]) -> None:
    master, origins, selection = inputs
    broken = copy.deepcopy(selection)
    broken["nations"]["AR"]["cities"][0]["code"] = "QQQ"
    path = tmp_path / "selection.json"
    path.write_text(json.dumps(broken))
    assert bc.main(offline_args(tmp_path, "--selection", str(path))) == 1
    assert not (tmp_path / "targets.json").exists()


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda s: s["nations"].pop("TV"), "missing nations: ['TV']"),
        (lambda s: s["nations"]["JP"]["cities"].append({"code": "TYO", "airports": ["HND"]}), "already used"),
        (lambda s: s["nations"]["JP"]["cities"][0].update(airports=["HND", "KIX"]), "airport KIX belongs to reference city OSA"),
        (lambda s: s["nations"]["SR"]["cities"][0].update(airports=["ORG"]), "not a flightable airport"),
        (lambda s: s["nations"]["MC"]["cities"][0].pop("located_in_iso2"), "needs located_in_iso2"),
        (lambda s: s["nations"]["AR"]["cities"].append({"code": "SCL", "airports": ["SCL"]}), "reference country is CL, not AR"),
        (lambda s: s["nations"]["AR"].update(centroid={"lat": 95, "lon": 0}), "centroid out of range"),
        (lambda s: s["nations"]["IS"].update(cities=[]), "IS: no cities selected"),
    ],
)
def test_build_reports_selection_errors(inputs: tuple[dict, dict, dict], fallback: bc.Reference, mutate: Any, message: str) -> None:
    master, origins, selection = inputs
    broken = copy.deepcopy(selection)
    mutate(broken)
    # Paramaribo's Zorg en Hoop field: a real reference airport that is not flightable.
    org = {"code": "ORG", "name": "Zorg En Hoop", "city_code": "PBM", "country_code": "SR", "time_zone": "America/Paramaribo",
           "iata_type": "airport", "flightable": False, "coordinates": {"lat": 5.81, "lon": -55.19}}
    reference = bc.Reference(countries=fallback.countries, cities=fallback.cities, airports={**fallback.airports, "ORG": org},
                             airlines=fallback.airlines, source="fallback")
    result = bc.build(master, origins, broken, reference)
    assert not result.ok
    assert any(message in e for e in result.errors), result.errors


def test_origin_metro_mismatch_is_reported(inputs: tuple[dict, dict, dict], fallback: bc.Reference) -> None:
    master, origins, selection = inputs
    stale = copy.deepcopy(origins)
    for o in stale["origins"]:
        if o["iata"] == "BWI":
            o["metro"] = "WAS"
    result = bc.build(master, stale, selection, fallback)
    assert result.ok
    assert any(w.startswith("origin BWI") and "'BWI'" in w for w in result.warnings)
    fixed = copy.deepcopy(origins)
    for o in fixed["origins"]:
        o["metro"] = fallback.airports[o["iata"]]["city_code"]
    assert not any(w.startswith("origin ") for w in bc.build(master, fixed, selection, fallback).warnings)
    assert bc.build(master, fixed, selection, fallback).targets["origins"][4]["metro"] == "BWI"  # copied verbatim
