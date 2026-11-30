"""STRICT registry integrity: exactly the user's 167 nations and 6 origins (ARCHITECTURE.md §4, §14).

The expected list below is the user-provided literal, embedded verbatim and independent of any
config file. Both config/nations_master.json and the generated config/targets.json must contain
exactly these 167 names (no more, no less) with unique ISO2 codes.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from skywatch.catalog import load_catalog
from skywatch.config import load_settings
from skywatch.jsonio import read_json
from skywatch.paths import NATIONS_MASTER_PATH, ORIGINS_PATH, TARGETS_PATH

# Verbatim from the user's specification. Do not edit.
USER_NATIONS_167 = (
    "Argentina, Bolivia, Brazil, Chile, Colombia, Ecuador, Guyana, Paraguay, Peru, Suriname, Uruguay, "
    "Venezuela, Belize, Guatemala, Honduras, El Salvador, Nicaragua, Panama, Cuba, Jamaica, Haiti, "
    "Antigua and Barbuda, Barbados, Dominica, Grenada, Saint Kitts and Nevis, Saint Lucia, "
    "Saint Vincent and the Grenadines, Trinidad and Tobago, Australia, New Zealand, Papua New Guinea, "
    "Fiji, Solomon Islands, Vanuatu, Samoa, Tonga, Kiribati, Micronesia, Marshall Islands, Palau, Nauru, "
    "Tuvalu, Iceland, Sweden, Finland, Denmark, Netherlands, Belgium, Luxembourg, Monaco, Andorra, "
    "Liechtenstein, San Marino, Malta, Estonia, Latvia, Lithuania, Belarus, Ukraine, Moldova, Russia, "
    "Slovenia, Bosnia and Herzegovina, Serbia, Montenegro, Albania, North Macedonia, Cyprus, Georgia, "
    "Armenia, Azerbaijan, Syria, Lebanon, Israel, Jordan, Iraq, Iran, Kuwait, Bahrain, Qatar, "
    "United Arab Emirates, Oman, Yemen, Saudi Arabia, Kazakhstan, Uzbekistan, Turkmenistan, Kyrgyzstan, "
    "Tajikistan, Afghanistan, Pakistan, India, Nepal, Bhutan, Bangladesh, Sri Lanka, Maldives, Mongolia, "
    "China, North Korea, South Korea, Japan, Myanmar, Thailand, Laos, Cambodia, Vietnam, Malaysia, "
    "Singapore, Brunei, Indonesia, Timor-Leste, Philippines, Morocco, Algeria, Libya, Egypt, Sudan, "
    "Mauritania, Mali, Niger, Senegal, Gambia, Guinea-Bissau, Guinea, Sierra Leone, Liberia, "
    "Côte d'Ivoire, Burkina Faso, Ghana, Togo, Benin, Nigeria, Cabo Verde, Chad, Central African Republic, "
    "Cameroon, Equatorial Guinea, Gabon, Republic of the Congo, Democratic Republic of the Congo, "
    "São Tomé and Príncipe, Angola, South Sudan, Eritrea, Ethiopia, Djibouti, Somalia, Kenya, Uganda, "
    "Rwanda, Burundi, Tanzania, Mozambique, Malawi, Zambia, Zimbabwe, Madagascar, Comoros, Mauritius, "
    "Seychelles, Namibia, Botswana, South Africa, Lesotho, Eswatini"
)
EXPECTED_NAMES: list[str] = [n.strip() for n in USER_NATIONS_167.split(",")]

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
    "Andorra": {"BCN": "ES", "TLS": "FR"},
    "Liechtenstein": {"ZRH": "CH"},
    "San Marino": {"RMI": "IT", "BLQ": "IT"},
}

# ARCHITECTURE.md §4: at least these stay in the registry, flagged restricted (never excluded).
RESTRICTED_AT_LEAST = {"KP", "UA", "YE", "SY", "LY", "AF", "SD", "SS", "SO", "RU", "BY"}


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
    assert len(names) == 167, f"{where}: {len(names)} nations, expected 167"
    missing = sorted(set(EXPECTED_NAMES) - set(names))
    extra = sorted(set(names) - set(EXPECTED_NAMES))
    assert not missing and not extra, f"{where}: missing={missing} extra={extra}"
    dupes = sorted({n for n in names if names.count(n) > 1})
    assert not dupes, f"{where}: duplicate names {dupes}"


def _assert_iso2(nations: list[dict[str, Any]], where: str) -> None:
    codes = [n["iso2"] for n in nations]
    assert all(re.fullmatch(r"[A-Z]{2}", c) for c in codes), f"{where}: malformed ISO2 in {codes}"
    assert len(set(codes)) == 167, f"{where}: ISO2 codes are not unique"


def test_user_literal_is_167_unique_names() -> None:
    assert len(EXPECTED_NAMES) == 167
    assert len(set(EXPECTED_NAMES)) == 167
    assert all(EXPECTED_NAMES)


# ---------------------------------------------------------------- nations_master.json
def test_master_has_exactly_the_167_names(master: dict[str, Any]) -> None:
    names = [n["name"] for n in master["nations"]]
    _assert_exact_names(names, "nations_master.json")
    assert names == EXPECTED_NAMES, "nations_master.json must keep the spec order"
    assert master.get("count") == 167
    _assert_iso2(master["nations"], "nations_master.json")


# ---------------------------------------------------------------- targets.json
def test_targets_has_exactly_the_167_names(targets: dict[str, Any], master: dict[str, Any]) -> None:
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
    assert counts["nations"] == 167
    assert counts["origins"] == 6
    assert counts["cities"] == len(cities)
    assert counts["routes"] == len(cities) * 6
    for n in targets["nations"]:
        assert n["cities"], f"{n['iso2']} has no cities"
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
    assert load_settings().origins == tuple(EXPECTED_ORIGINS)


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


def test_restricted_nations_stay_listed(targets: dict[str, Any]) -> None:
    by_iso = {n["iso2"]: n for n in targets["nations"]}
    for iso2 in sorted(RESTRICTED_AT_LEAST):
        n = by_iso[iso2]
        assert n["restricted"] is True, f"{iso2} must be restricted"
        assert (n.get("restriction_note") or "").strip(), f"{iso2} needs a restriction_note"
        assert n["cities"], f"{iso2} must stay monitored"


def test_catalog_loads_and_validates() -> None:
    settings = load_settings()
    catalog = load_catalog()
    catalog.validate(expected_origins=settings.origins)
    assert len(catalog) == 167
    assert catalog.origin_codes == tuple(EXPECTED_ORIGINS)
    assert len(catalog.route_keys()) == len(catalog.cities()) * 6
