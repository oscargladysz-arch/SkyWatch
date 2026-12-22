"""STRICT registry integrity: exactly the user's 119 nations and 6 origins (ARCHITECTURE.md §4, §14).

The expected list below is the user-provided literal, embedded verbatim and independent of any
config file. Both config/nations_master.json and the generated config/targets.json must contain
exactly these 119 names (no more, no less) with unique ISO2 codes.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from skywatch.catalog import CatalogError, catalog_from_dict, load_catalog
from skywatch.config import load_settings
from skywatch.jsonio import read_json
from skywatch.paths import NATIONS_MASTER_PATH, ORIGINS_PATH, SETTINGS_PATH, TARGETS_PATH
from tests.fixtures.core import small_catalog_doc

# The user's 119 nations, in the order of the original specification. Do not edit.
USER_NATIONS_119 = (
    "Argentina, Bolivia, Brazil, Chile, Ecuador, Paraguay, Peru, Suriname, Uruguay, Belize, "
    "El Salvador, Panama, Cuba, Jamaica, Antigua and Barbuda, Barbados, Dominica, Grenada, "
    "Saint Kitts and Nevis, Saint Lucia, Saint Vincent and the Grenadines, Australia, New Zealand, "
    "Fiji, Solomon Islands, Vanuatu, Samoa, Tonga, Kiribati, Micronesia, Marshall Islands, Palau, "
    "Nauru, Tuvalu, Iceland, Sweden, Finland, Denmark, Netherlands, Belgium, Luxembourg, Monaco, "
    "Andorra, Liechtenstein, San Marino, Malta, Estonia, Latvia, Lithuania, Moldova, Slovenia, "
    "Bosnia and Herzegovina, Serbia, Montenegro, Albania, North Macedonia, Cyprus, Georgia, Armenia, "
    "Kazakhstan, Uzbekistan, Turkmenistan, Kyrgyzstan, Tajikistan, India, Nepal, Bhutan, Bangladesh, "
    "Sri Lanka, Maldives, Mongolia, China, South Korea, Japan, Thailand, Laos, Cambodia, Vietnam, "
    "Malaysia, Singapore, Brunei, Indonesia, Timor-Leste, Philippines, Morocco, Algeria, Egypt, "
    "Senegal, Gambia, Guinea, Sierra Leone, Liberia, Côte d'Ivoire, Ghana, Togo, Benin, Cabo Verde, "
    "Cameroon, Equatorial Guinea, Gabon, Republic of the Congo, São Tomé and Príncipe, Angola, Eritrea, "
    "Djibouti, Tanzania, Mozambique, Malawi, Zambia, Zimbabwe, Madagascar, Comoros, Mauritius, "
    "Seychelles, Namibia, Botswana, South Africa, Lesotho, Eswatini"
)
EXPECTED_NAMES: list[str] = [n.strip() for n in USER_NATIONS_119.split(",")]

# Nations per region (region -> continent, count), in master order. All 15 regions stay represented.
EXPECTED_REGIONS: dict[str, tuple[str, int]] = {
    "South America": ("Americas", 9),
    "Central America": ("Americas", 3),
    "Caribbean": ("Americas", 9),
    "Oceania": ("Oceania", 13),
    "Europe": ("Europe", 23),
    "Middle East & Caucasus": ("Asia", 2),
    "Central Asia": ("Asia", 5),
    "South Asia": ("Asia", 6),
    "East Asia": ("Asia", 4),
    "Southeast Asia": ("Asia", 10),
    "North Africa": ("Africa", 3),
    "West Africa": ("Africa", 10),
    "Central Africa": ("Africa", 6),
    "East Africa": ("Africa", 11),
    "Southern Africa": ("Africa", 5),
}

# Exact spec coordinates, canonical order.
EXPECTED_ORIGINS: dict[str, tuple[float, float]] = {
    "EWR": (40.6895, -74.1745),
    "JFK": (40.6413, -73.7781),
    "PHL": (39.8744, -75.2424),
    "IAD": (38.9531, -77.4565),
    "BWI": (39.1774, -76.6684),
    "DCA": (38.8512, -77.0402),
}

# Airport-less microstates -> gateway city codes and the country each gateway sits in.
EXPECTED_GATEWAYS: dict[str, dict[str, str]] = {
    "Monaco": {"NCE": "FR"},
    "Andorra": {"BCN": "ES"},
    "Liechtenstein": {"ZRH": "CH"},
    "San Marino": {"BLQ": "IT"},
}

# Nations with travel restrictions are not on the list, so `restricted` and `restriction_note` are false and null
# for every nation of the registry.
NOT_ON_THE_LIST = {"HT", "BY", "UA", "RU", "SY", "IR", "YE", "AF", "KP", "LY", "SD", "SS", "SO"}


@pytest.fixture(scope="module")
def master() -> dict[str, Any]:
    doc = read_json(NATIONS_MASTER_PATH)
    assert doc, f"missing {NATIONS_MASTER_PATH}"
    return doc


@pytest.fixture(scope="module")
def targets() -> dict[str, Any]:
    doc = read_json(TARGETS_PATH)
    assert doc, f"missing {TARGETS_PATH} (generate it with: python scripts/build_catalog.py)"
    return doc


def _assert_exact_names(names: list[str], where: str) -> None:
    assert len(names) == 119, f"{where}: {len(names)} nations, expected 119"
    missing = sorted(set(EXPECTED_NAMES) - set(names))
    extra = sorted(set(names) - set(EXPECTED_NAMES))
    assert not missing and not extra, f"{where}: missing={missing} extra={extra}"
    dupes = sorted({n for n in names if names.count(n) > 1})
    assert not dupes, f"{where}: duplicate names {dupes}"


def _assert_iso2(nations: list[dict[str, Any]], where: str) -> None:
    codes = [n["iso2"] for n in nations]
    assert all(re.fullmatch(r"[A-Z]{2}", c) for c in codes), f"{where}: malformed ISO2 in {codes}"
    assert len(set(codes)) == 119, f"{where}: ISO2 codes are not unique"


def test_user_literal_is_119_unique_names() -> None:
    assert len(EXPECTED_NAMES) == 119
    assert len(set(EXPECTED_NAMES)) == 119
    assert all(EXPECTED_NAMES)


# ---------------------------------------------------------------- nations_master.json
def test_master_has_exactly_the_119_names(master: dict[str, Any]) -> None:
    names = [n["name"] for n in master["nations"]]
    _assert_exact_names(names, "nations_master.json")
    assert names == EXPECTED_NAMES, "nations_master.json must keep the spec order"
    assert master.get("count") == 119
    _assert_iso2(master["nations"], "nations_master.json")


def test_master_region_table_matches_the_nations(master: dict[str, Any]) -> None:
    table = {r["name"]: (r["continent"], r["count"]) for r in master["regions"]}
    assert table == EXPECTED_REGIONS
    assert [r["name"] for r in master["regions"]] == list(EXPECTED_REGIONS), "regions must keep the spec order"
    assert sum(count for _, count in EXPECTED_REGIONS.values()) == 119
    counted: dict[str, tuple[str, int]] = {}
    for n in master["nations"]:
        continent, count = counted.get(n["region"], (n["continent"], 0))
        assert continent == n["continent"], f"{n['iso2']}: region {n['region']} spans two continents"
        counted[n["region"]] = (continent, count + 1)
    assert counted == EXPECTED_REGIONS, "regions[].count must equal the nations listed per region"
    assert list(counted) == list(EXPECTED_REGIONS), "nations must stay grouped by region in spec order"


# ---------------------------------------------------------------- targets.json
def test_targets_has_exactly_the_119_names(targets: dict[str, Any], master: dict[str, Any]) -> None:
    names = [n["name"] for n in targets["nations"]]
    _assert_exact_names(names, "targets.json")
    assert names == EXPECTED_NAMES, "targets.json must keep the master order"
    _assert_iso2(targets["nations"], "targets.json")
    want = {n["name"]: n["iso2"] for n in master["nations"]}
    have = {n["name"]: n["iso2"] for n in targets["nations"]}
    assert have == want, "targets.json ISO2 codes differ from nations_master.json"


def test_targets_counts_and_cities(targets: dict[str, Any]) -> None:
    cities = [c for n in targets["nations"] for c in n["cities"]]
    counts = targets["counts"]
    assert counts["nations"] == 119
    assert counts["origins"] == 6
    assert counts["cities"] == len(cities)
    assert counts["cities"] == 119, "one city per nation"
    for n in targets["nations"]:
        assert len(n["cities"]) == 1, f"{n['iso2']} must have exactly one city"
    codes = [c["code"] for c in cities]
    assert len(codes) == len(set(codes)), "city codes must be unique across the catalog"
    owner: dict[str, str] = {}
    for c in cities:
        assert c["airports"], f"city {c['code']} has no airports"
        for a in c["airports"]:
            assert owner.setdefault(a, c["code"]) == c["code"], f"airport {a} belongs to two cities"


def _assert_origins(origins: list[dict[str, Any]], where: str) -> None:
    assert [o["iata"] for o in origins] == list(EXPECTED_ORIGINS), f"{where}: origin set/order"
    for o in origins:
        lat, lon = EXPECTED_ORIGINS[o["iata"]]
        assert (o["lat"], o["lon"]) == (lat, lon), f"{where}: {o['iata']} coordinates {o['lat']},{o['lon']}"


def test_origins_exact_coordinates(targets: dict[str, Any]) -> None:
    _assert_origins(read_json(ORIGINS_PATH)["origins"], "origins.json")
    _assert_origins(targets["origins"], "targets.json")
    assert load_settings(SETTINGS_PATH).origins == tuple(EXPECTED_ORIGINS)


def test_gateway_mappings(targets: dict[str, Any]) -> None:
    by_name = {n["name"]: n for n in targets["nations"]}
    for name, gateways in EXPECTED_GATEWAYS.items():
        nation = by_name[name]
        assert nation["is_gateway"] is True, f"{name} must be is_gateway"
        assert (nation.get("gateway_note") or "").strip(), f"{name} needs a gateway_note"
        cities = {c["code"]: c for c in nation["cities"]}
        assert set(cities) == set(gateways), f"{name} gateways {sorted(cities)} != {sorted(gateways)}"
        for code, host in gateways.items():
            city = cities[code]
            assert code in city["airports"], f"{name}/{code}: airport list {city['airports']}"
            assert city["is_gateway"] is True, f"{name}/{code} must be is_gateway"
            assert (city.get("gateway_note") or "").strip(), f"{name}/{code} needs a gateway_note"
            assert city["located_in_iso2"] == host, f"{name}/{code} located in {city['located_in_iso2']}"
    others = [n["name"] for n in targets["nations"] if n["is_gateway"] and n["name"] not in EXPECTED_GATEWAYS]
    assert not others, f"unexpected gateway nations: {others}"


def test_no_nation_is_restricted(targets: dict[str, Any], master: dict[str, Any]) -> None:
    for doc, where in ((master, "nations_master.json"), (targets, "targets.json")):
        found = sorted(NOT_ON_THE_LIST & {n["iso2"] for n in doc["nations"]})
        assert not found, f"{where}: these nations are not on the list: {found}"
    for n in targets["nations"]:
        assert n["restricted"] is False, f"{n['iso2']} must not be restricted"
        assert n["restriction_note"] is None, f"{n['iso2']} must not carry a restriction_note"


# ---------------------------------------------------------------- the catalog of the runs
def test_catalog_loads_and_validates() -> None:
    settings = load_settings()
    catalog = load_catalog()
    catalog.validate(expected_origins=settings.origins, known_cities=settings.kiwi.self_transfer)
    assert len(catalog.nations) == len(catalog.cities()) == 119
    assert catalog.origin_codes == tuple(EXPECTED_ORIGINS)


def test_the_origins_of_the_settings_must_be_those_of_the_registry() -> None:
    codes = tuple(EXPECTED_ORIGINS)
    for other in (codes[:5], (*codes, "LGA"), codes[::-1], ()):
        with pytest.raises(CatalogError, match=r"^origins .* != settings"):
            load_catalog().validate(expected_origins=other)


@pytest.mark.parametrize(
    ("codes", "named"),
    [
        (["KEF"], "KEF"),  # an airport of a monitored city; the city is REK
        (["DXN"], "DXN"),
        (["LHR"], "LHR"),
        (["fun"], "fun"),
        (["FUN", "XXX", "TRW", "MAD", "HND", "CDG", "DXN", "LHR"], "CDG, DXN, HND, LHR, MAD, XXX"),
    ],
)
def test_a_city_that_the_settings_name_must_be_a_city_code_of_the_registry(codes: list[str], named: str) -> None:
    with pytest.raises(CatalogError) as caught:
        load_catalog().validate(known_cities=codes)
    assert str(caught.value) == f"kiwi.self_transfer names no city of config/targets.json: {named}"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda peru: peru.update(name="Perú"), "nations differ from master list"),
        (lambda peru: peru.update(cities=[]), "PE has no cities"),
        (lambda peru: peru["cities"][0].update(airports=[]), "city LIM has no airports"),
        (lambda peru: peru["cities"][0].update(is_gateway=True), "gateway city LIM needs gateway_note"),
        (lambda peru: peru.update(is_gateway=True), "gateway nation PE needs gateway_note"),
    ],
)
def test_validate_names_what_is_wrong(tmp_path: Path, change: Callable[[dict[str, Any]], None], message: str) -> None:
    doc = small_catalog_doc()
    master = tmp_path / "master.json"
    master.write_text(json.dumps({"nations": doc["nations"]}), encoding="utf-8")
    catalog_from_dict(doc).validate(master_path=master)
    change(doc["nations"][0])
    with pytest.raises(CatalogError, match=message):
        catalog_from_dict(doc).validate(master_path=master)


@pytest.mark.parametrize(("name", "limit"), [("lat", 90), ("lat", -90), ("lon", 180), ("lon", -180)])
def test_every_point_must_lie_on_the_globe(tmp_path: Path, name: str, limit: int) -> None:
    master = tmp_path / "master.json"
    master.write_text(json.dumps({"nations": small_catalog_doc()["nations"]}), encoding="utf-8")
    for message in ("PE centroid out of range", "city LIM coordinates out of range"):
        doc = small_catalog_doc()
        peru = doc["nations"][0]
        point = peru["centroid"] if "centroid" in message else peru["cities"][0]
        point[name] = limit
        catalog_from_dict(doc).validate(master_path=master)
        point[name] = limit * 1.001
        with pytest.raises(CatalogError, match=message):
            catalog_from_dict(doc).validate(master_path=master)


def test_a_code_belongs_to_one_city() -> None:
    doc = small_catalog_doc(second_city=True)
    second = doc["nations"][0]["cities"][1]
    second["airports"] = ["PE2", "LIM"]
    with pytest.raises(CatalogError, match="airport LIM mapped to both LIM and PE2"):
        catalog_from_dict(doc)
    second["code"] = "TYO"
    with pytest.raises(CatalogError, match="duplicate city code TYO"):
        catalog_from_dict(doc)


def test_a_missing_file_is_a_catalog_error(tmp_path: Path) -> None:
    with pytest.raises(CatalogError, match=r"targets\.json not found; run: python scripts/build_catalog\.py"):
        load_catalog(tmp_path / "targets.json")
    with pytest.raises(CatalogError, match=r"missing .*master\.json"):
        load_catalog().validate(master_path=tmp_path / "master.json")
