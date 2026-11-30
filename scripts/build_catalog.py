#!/usr/bin/env python3
"""Deterministic registry builder: config/targets.json + config/airlines.json (ARCHITECTURE.md §4).

Inputs
  config/nations_master.json   frozen 167 nations (order, names, region, continent)
  config/origins.json          frozen 6 origins (copied verbatim into targets.json)
  config/city_selection.json   curated cities per nation, centroids, gateway and restriction notes
  Travelpayouts static reference data (countries, cities, airports, airlines; public, no token)

Where the reference data comes from
  default              download (raw files cached in data/cache/reference/, reused for 24 h);
                       on any network/parse failure, or if the live data no longer matches the
                       curated selection, fall back to the committed subset in config/reference/
  --offline            committed subset only; never touches the network
  --refresh-reference  fresh download, then rewrite config/reference/ (the small committed subset)

The output contains no timestamps, so identical inputs give byte-identical files. The reference
digest is computed over the extracted subset, so a network build and an offline build of the same
data report the same digest.

Exit codes: 0 ok; 1 validation failed (nothing written) or refresh impossible; 2 usage error;
3 `--check` found that the committed outputs are stale.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # allow `python scripts/build_catalog.py` from anywhere
    sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from skywatch import paths  # noqa: E402
from skywatch.catalog import CatalogError, catalog_from_dict, load_catalog  # noqa: E402
from skywatch.config import load_settings  # noqa: E402
from skywatch.geo import haversine_km  # noqa: E402
from skywatch.jsonio import dumps_compact, dumps_deterministic, read_json, write_json, write_text_if_changed  # noqa: E402

REFERENCE_KINDS: tuple[str, ...] = ("countries", "cities", "airports", "airlines")
REFERENCE_URL = "https://api.travelpayouts.com/data/en/{kind}.json"
CACHE_DIR = paths.DATA_DIR / "cache" / "reference"
CACHE_MAX_AGE_SECONDS = 24 * 3600
DOWNLOAD_TIMEOUT_SECONDS = 60.0
COORD_DP = 4  # ~11 m; keeps the generated file stable and readable
AIRPORT_FAR_KM = 150.0  # sanity warning: primary airport unusually far from its city's coordinates
EXTRA_COUNTRIES: tuple[str, ...] = ("US",)  # the origins' country
AIRLINE_IATA_RE = re.compile(r"^[A-Z0-9]{2}$")
SCHEMA_VERSION = 1

# Fields kept from each Travelpayouts table (everything else is dropped from the committed subset).
KEEP_FIELDS: dict[str, tuple[str, ...]] = {
    "countries": ("code", "name"),
    "cities": ("code", "name", "country_code", "time_zone", "coordinates", "has_flightable_airport"),
    "airports": ("code", "name", "city_code", "country_code", "time_zone", "iata_type", "flightable", "coordinates"),
    "airlines": ("code", "name"),
}


class ReferenceDataError(RuntimeError):
    """Reference data is missing or malformed."""


# --------------------------------------------------------------------------------------------
# Reference data
# --------------------------------------------------------------------------------------------
def _slim(kind: str, rec: Mapping[str, Any]) -> dict[str, Any] | None:
    """Keep only the fields the builder uses. Returns None for records without a usable code."""
    code = rec.get("code")
    if not isinstance(code, str) or not code.strip():
        return None
    out: dict[str, Any] = {}
    for key in KEEP_FIELDS[kind]:
        value = rec.get(key)
        if key == "name" and not value:
            translations = rec.get("name_translations") or {}
            value = translations.get("en") if isinstance(translations, Mapping) else None
        if key == "coordinates":
            if isinstance(value, Mapping) and value.get("lat") is not None and value.get("lon") is not None:
                value = {"lat": float(value["lat"]), "lon": float(value["lon"])}
            else:
                value = None
        out[key] = value
    out["code"] = code.strip()
    return out


def _records(raw: Any, kind: str) -> list[dict[str, Any]]:
    """Accept a raw Travelpayouts list or a committed-subset wrapper {"records": [...]}."""
    if isinstance(raw, Mapping):
        raw = raw.get("records")
    if not isinstance(raw, list) or not raw:
        raise ReferenceDataError(f"{kind}: expected a non-empty JSON list")
    out: list[dict[str, Any]] = []
    for rec in raw:
        if isinstance(rec, Mapping):
            slim = _slim(kind, rec)
            if slim is not None:
                out.append(slim)
    if not out:
        raise ReferenceDataError(f"{kind}: no usable records")
    return out


@dataclass(frozen=True, slots=True)
class Reference:
    """Travelpayouts reference tables keyed by code (only the fields the builder uses)."""

    countries: dict[str, dict[str, Any]]
    cities: dict[str, dict[str, Any]]
    airports: dict[str, dict[str, Any]]
    airlines: dict[str, dict[str, Any]]
    source: str  # "travelpayouts" | "fallback"

    @classmethod
    def from_raw(cls, raw: Mapping[str, Any], source: str) -> Reference:
        tables: dict[str, dict[str, dict[str, Any]]] = {}
        for kind in REFERENCE_KINDS:
            if kind not in raw:
                raise ReferenceDataError(f"missing reference table {kind!r}")
            table: dict[str, dict[str, Any]] = {}
            for rec in _records(raw[kind], kind):
                table.setdefault(rec["code"], rec)  # Travelpayouts codes are unique; keep first if not
            tables[kind] = table
        return cls(source=source, **tables)


def download_reference(
    *,
    cache_dir: Path = CACHE_DIR,
    max_age_seconds: float | None = CACHE_MAX_AGE_SECONDS,
    transport: httpx.BaseTransport | None = None,
    timeout: float = DOWNLOAD_TIMEOUT_SECONDS,
) -> Reference:
    """Download the four public reference files (no token), caching the raw bodies in `cache_dir`.

    A cached file younger than `max_age_seconds` is reused; `None` forces a fresh download.
    Raises httpx.HTTPError / ReferenceDataError / ValueError on failure.
    """
    raw: dict[str, Any] = {}
    with httpx.Client(transport=transport, timeout=timeout, follow_redirects=True) as client:
        for kind in REFERENCE_KINDS:
            cached = cache_dir / f"{kind}.json"
            fresh = (
                max_age_seconds is not None
                and cached.exists()
                and time.time() - cached.stat().st_mtime < max_age_seconds
            )
            if fresh:
                raw[kind] = json.loads(cached.read_text(encoding="utf-8"))
                continue
            resp = client.get(REFERENCE_URL.format(kind=kind))
            resp.raise_for_status()
            raw[kind] = resp.json()
            _records(raw[kind], kind)  # validate before caching
            write_text_if_changed(cached, resp.text)
    return Reference.from_raw(raw, "travelpayouts")


def load_fallback(reference_dir: Path = paths.REFERENCE_DIR) -> Reference:
    """Load the committed subset (config/reference/*.json)."""
    raw: dict[str, Any] = {}
    for kind in REFERENCE_KINDS:
        p = reference_dir / f"{kind}.json"
        doc = read_json(p)
        if doc is None:
            raise ReferenceDataError(f"missing committed reference file {p}")
        raw[kind] = doc
    return Reference.from_raw(raw, "fallback")


def _selected_cities(selection: Mapping[str, Any]) -> Iterable[dict[str, Any]]:
    for entry in selection.get("nations", {}).values():
        yield from entry.get("cities", [])


def extract_subset(
    ref: Reference,
    selection: Mapping[str, Any],
    master: Mapping[str, Any],
    origins: Sequence[Mapping[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """The small subset of `ref` the builder needs: this is what config/reference/ commits.

    countries: the 167 nations + US + gateway host countries; cities: selected cities + the
    origins' metro cities; airports: selected airports + the 6 origin airports; airlines: every
    airline with a 2-character IATA code. Records keep only KEEP_FIELDS, sorted by code.
    """
    origin_iatas = [str(o["iata"]) for o in origins]
    city_codes = {str(c["code"]) for c in _selected_cities(selection)}
    city_codes |= {str(o["metro"]) for o in origins if o.get("metro")}
    city_codes |= {ref.airports[a]["city_code"] for a in origin_iatas if a in ref.airports}
    airport_codes = {str(a) for c in _selected_cities(selection) for a in c.get("airports", [])}
    airport_codes |= set(origin_iatas)
    country_codes = {str(n["iso2"]) for n in master["nations"]} | set(EXTRA_COUNTRIES)
    country_codes |= {ref.cities[c]["country_code"] for c in city_codes if c in ref.cities}
    airlines = [
        a
        for code, a in ref.airlines.items()
        if AIRLINE_IATA_RE.match(code) and isinstance(a.get("name"), str) and a["name"].strip()
    ]
    return {
        "airlines": sorted(airlines, key=lambda r: r["code"]),
        "airports": sorted((ref.airports[c] for c in airport_codes if c in ref.airports), key=lambda r: r["code"]),
        "cities": sorted((ref.cities[c] for c in city_codes if c in ref.cities), key=lambda r: r["code"]),
        "countries": sorted(
            (ref.countries[c] for c in country_codes if c in ref.countries), key=lambda r: r["code"]
        ),
    }


def subset_digest(subset: Mapping[str, Any]) -> str:
    return "sha256:" + hashlib.sha256(dumps_compact(subset).encode("utf-8")).hexdigest()


def write_reference_subset(subset: Mapping[str, list[dict[str, Any]]], reference_dir: Path) -> list[Path]:
    """Write the committed fallback (one record per line for small git diffs). Returns changed files."""
    changed: list[Path] = []
    for kind in REFERENCE_KINDS:
        doc = {
            "records": subset[kind],
            "schema_version": SCHEMA_VERSION,
            "source": REFERENCE_URL.format(kind=kind),
            "note": "SkyWatch subset (fields and records the catalog builder needs). "
            "Regenerate: python scripts/build_catalog.py --refresh-reference",
        }
        p = reference_dir / f"{kind}.json"
        if write_json(p, doc, expand_keys=("records",)):
            changed.append(p)
    return changed


# --------------------------------------------------------------------------------------------
# Build
# --------------------------------------------------------------------------------------------
@dataclass(slots=True)
class BuildResult:
    targets: dict[str, Any]
    airlines: dict[str, Any]
    subset: dict[str, list[dict[str, Any]]]
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _coord(value: float) -> float:
    return round(float(value), COORD_DP)


def _note(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def build(
    master: Mapping[str, Any],
    origins_doc: Mapping[str, Any],
    selection: Mapping[str, Any],
    ref: Reference,
) -> BuildResult:
    """Combine the curated selection with reference data into the §4 registry (pure, no I/O)."""
    errors: list[str] = []
    warnings: list[str] = []
    origins = list(origins_doc["origins"])
    sel_nations: Mapping[str, Any] = selection.get("nations", {})
    master_iso = [str(n["iso2"]) for n in master["nations"]]

    extra = sorted(set(sel_nations) - set(master_iso))
    missing = [iso for iso in master_iso if iso not in sel_nations]
    if extra:
        errors.append(f"city_selection has nations not in the master list: {extra}")
    if missing:
        errors.append(f"city_selection is missing nations: {missing}")

    # Origins: must exist; report metro codes that disagree with the reference city linkage.
    for o in origins:
        ap = ref.airports.get(o["iata"])
        if ap is None:
            errors.append(f"origin {o['iata']}: not in reference airports")
        elif ap.get("city_code") != o.get("metro"):
            warnings.append(
                f"origin {o['iata']}: origins.json metro {o.get('metro')!r} but Travelpayouts city_code is "
                f"{ap.get('city_code')!r} (rows for {o.get('metro')!r} never come from a {o['iata']} query)"
            )

    nations_out: list[dict[str, Any]] = []
    seen_city: dict[str, str] = {}
    airport_owner: dict[str, str] = {}
    for m in master["nations"]:
        iso = str(m["iso2"])
        entry = sel_nations.get(iso)
        if entry is None:
            continue
        centroid = entry.get("centroid") or {}
        try:
            c_lat, c_lon = float(centroid["lat"]), float(centroid["lon"])
        except (KeyError, TypeError, ValueError):
            errors.append(f"{iso}: centroid must be {{'lat': float, 'lon': float}}")
            c_lat = c_lon = 0.0
        if not (-90 <= c_lat <= 90 and -180 <= c_lon <= 180):
            errors.append(f"{iso}: centroid out of range")
        nation_gateway_note = _note(entry.get("gateway_note"))
        restriction_note = _note(entry.get("restriction_note"))
        cities_in = entry.get("cities") or []
        if not cities_in:
            errors.append(f"{iso}: no cities selected")

        cities_out: list[dict[str, Any]] = []
        for c in cities_in:
            code = str(c.get("code", "")).upper()
            where = f"{iso}/{code}"
            rc = ref.cities.get(code)
            if rc is None:
                errors.append(f"{where}: city code not in reference cities")
                continue
            if code in seen_city:
                errors.append(f"{where}: city code already used by {seen_city[code]}")
            seen_city[code] = iso
            if not rc.get("has_flightable_airport"):
                errors.append(f"{where}: reference says the city has no flightable airport")

            ref_country = rc.get("country_code")
            gateway_note = _note(c.get("gateway_note"))
            located_in = str(c.get("located_in_iso2") or iso).upper()
            if gateway_note:
                if located_in == iso:
                    errors.append(f"{where}: gateway city needs located_in_iso2 (host country)")
                if ref_country != located_in:
                    errors.append(f"{where}: reference country {ref_country} != located_in_iso2 {located_in}")
            else:
                if located_in != iso:
                    errors.append(f"{where}: located outside {iso} but has no gateway_note")
                if ref_country != iso:
                    errors.append(f"{where}: reference country is {ref_country}, not {iso}")
            if nation_gateway_note and not gateway_note:
                errors.append(f"{where}: cities of a gateway nation must be gateway cities")
            if gateway_note and not nation_gateway_note:
                errors.append(f"{where}: gateway city in a nation without gateway_note")

            airports = [str(a).upper() for a in c.get("airports") or []]
            if not airports:
                errors.append(f"{where}: no airports listed")
            if len(set(airports)) != len(airports):
                errors.append(f"{where}: duplicate airports {airports}")
            for a in airports:
                ra = ref.airports.get(a)
                if ra is None:
                    errors.append(f"{where}: airport {a} not in reference airports")
                    continue
                if ra.get("city_code") != code:
                    errors.append(f"{where}: airport {a} belongs to reference city {ra.get('city_code')}")
                if ra.get("iata_type") != "airport" or not ra.get("flightable"):
                    errors.append(f"{where}: airport {a} is not a flightable airport")
                if a in airport_owner and airport_owner[a] != code:
                    errors.append(f"{where}: airport {a} already belongs to {airport_owner[a]}")
                airport_owner[a] = code

            coords = rc.get("coordinates")
            if not coords:
                errors.append(f"{where}: reference city has no coordinates")
                continue
            lat, lon = _coord(coords["lat"]), _coord(coords["lon"])
            primary = ref.airports.get(airports[0]) if airports else None
            if primary and primary.get("coordinates"):
                pc = primary["coordinates"]
                km = haversine_km(lat, lon, pc["lat"], pc["lon"])
                if km > AIRPORT_FAR_KM:
                    warnings.append(f"{where}: primary airport {airports[0]} is {km:.0f} km from the city point")
            cities_out.append(
                {
                    "airports": airports,
                    "code": code,
                    "gateway_note": gateway_note,
                    "is_gateway": bool(gateway_note),
                    "lat": lat,
                    "located_in_iso2": located_in,
                    "lon": lon,
                    "name": _note(c.get("name")) or _note(rc.get("name")) or code,
                    "tz": rc.get("time_zone"),
                }
            )

        nations_out.append(
            {
                "centroid": {"lat": _coord(c_lat), "lon": _coord(c_lon)},
                "cities": cities_out,
                "continent": m["continent"],
                "gateway_note": nation_gateway_note,
                "is_gateway": bool(nation_gateway_note),
                "iso2": iso,
                "name": m["name"],
                "region": m["region"],
                "restricted": bool(restriction_note),
                "restriction_note": restriction_note,
            }
        )

    # An airport code that equals ANOTHER catalog city's code would be shadowed by the city lookup.
    for a, owner in sorted(airport_owner.items()):
        if a in seen_city and a != owner:
            errors.append(f"airport {a} (city {owner}) collides with catalog city code {a}")

    subset = extract_subset(ref, selection, master, origins)
    n_cities = sum(len(n["cities"]) for n in nations_out)
    origin_keys = ("iata", "name", "short_name", "metro", "lat", "lon", "tz")
    targets = {
        "counts": {
            "cities": n_cities,
            "nations": len(nations_out),
            "origins": len(origins),
            "routes": n_cities * len(origins),
        },
        "nations": nations_out,
        "origins": [{k: o.get(k) for k in origin_keys} for o in origins],
        "schema_version": SCHEMA_VERSION,
        "source": {"reference": ref.source, "reference_digest": subset_digest(subset)},
    }
    airlines = {
        "airlines": {r["code"]: r["name"].strip() for r in subset["airlines"]},
        "schema_version": SCHEMA_VERSION,
    }
    return BuildResult(targets=targets, airlines=airlines, subset=subset, errors=errors, warnings=warnings)


def render_targets(targets: Mapping[str, Any]) -> str:
    """targets.json text: one nation per line (small git diffs), sorted keys, no timestamps."""
    return dumps_deterministic(targets, expand_keys=("nations", "origins"))


def render_airlines(airlines: Mapping[str, Any]) -> str:
    return dumps_deterministic(airlines, expand_keys=("airlines",))


# --------------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------------
def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Build config/targets.json and config/airlines.json.")
    p.add_argument("--offline", action="store_true", help="use only the committed reference subset")
    p.add_argument(
        "--refresh-reference",
        action="store_true",
        help="download fresh reference data and rewrite config/reference/ from it",
    )
    p.add_argument("--check", action="store_true", help="exit 3 if outputs would change (writes nothing)")
    p.add_argument("--verbose", action="store_true", help="also list all warnings")
    p.add_argument("--master", type=Path, default=paths.NATIONS_MASTER_PATH)
    p.add_argument("--origins", type=Path, default=paths.ORIGINS_PATH)
    p.add_argument("--selection", type=Path, default=paths.CITY_SELECTION_PATH)
    p.add_argument("--settings", type=Path, default=paths.SETTINGS_PATH)
    p.add_argument("--reference-dir", type=Path, default=paths.REFERENCE_DIR)
    p.add_argument("--cache-dir", type=Path, default=CACHE_DIR)
    p.add_argument("--targets-out", type=Path, default=paths.TARGETS_PATH)
    p.add_argument("--airlines-out", type=Path, default=paths.AIRLINES_PATH)
    return p


def _print_summary(result: BuildResult, master: Mapping[str, Any], wrote: list[str]) -> None:
    t = result.targets
    nations = t["nations"]
    regions = [n["region"] for n in master["nations"]]
    per_region: Counter[str] = Counter()
    for n in nations:
        per_region[n["region"]] += len(n["cities"])
    ordered = list(dict.fromkeys(regions))
    print("SkyWatch catalog")
    print(f"  source     {t['source']['reference']}  {t['source']['reference_digest'][:23]}...")
    print(
        f"  nations    {t['counts']['nations']}  (gateway {sum(n['is_gateway'] for n in nations)}, "
        f"restricted {sum(n['restricted'] for n in nations)})"
    )
    print(f"  cities     {t['counts']['cities']}")
    print(f"  routes     {t['counts']['routes']}  ({t['counts']['cities']} cities x {t['counts']['origins']} origins)")
    print(f"  airlines   {len(result.airlines['airlines'])}")
    print("  by region  " + " | ".join(f"{r} {per_region[r]}" for r in ordered))
    for line in wrote:
        print(f"  {line}")


def main(argv: Sequence[str] | None = None, *, transport: httpx.BaseTransport | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.offline and args.refresh_reference:
        print("error: --offline and --refresh-reference are mutually exclusive", file=sys.stderr)
        return 2

    master = read_json(args.master)
    origins_doc = read_json(args.origins)
    selection = read_json(args.selection)
    for path, doc in ((args.master, master), (args.origins, origins_doc), (args.selection, selection)):
        if not doc:
            print(f"error: missing input {path}", file=sys.stderr)
            return 1

    notices: list[str] = []
    if args.offline:
        ref = load_fallback(args.reference_dir)
    else:
        try:
            ref = download_reference(
                cache_dir=args.cache_dir,
                max_age_seconds=None if args.refresh_reference else CACHE_MAX_AGE_SECONDS,
                transport=transport,
            )
        except (httpx.HTTPError, ReferenceDataError, ValueError, OSError) as exc:
            if args.refresh_reference:
                print(f"error: cannot refresh reference data: {exc}", file=sys.stderr)
                return 1
            notices.append(f"network reference unavailable ({type(exc).__name__}: {exc}); using committed fallback")
            ref = load_fallback(args.reference_dir)

    result = build(master, origins_doc, selection, ref)
    if not result.ok and ref.source == "travelpayouts" and not args.refresh_reference:
        notices.append(
            f"live reference data disagrees with city_selection.json ({len(result.errors)} problems, "
            f"first: {result.errors[0]}); using committed fallback"
        )
        result = build(master, origins_doc, selection, load_fallback(args.reference_dir))
    for n in notices:
        print(f"NOTICE: {n}", file=sys.stderr)
    if not result.ok:
        print(f"error: catalog build failed with {len(result.errors)} problem(s):", file=sys.stderr)
        for e in result.errors:
            print(f"  - {e}", file=sys.stderr)
        return 1

    settings = load_settings(args.settings)
    try:
        catalog = catalog_from_dict(result.targets, airlines=result.airlines["airlines"])
        catalog.validate(expected_origins=settings.origins, master_path=args.master)
    except CatalogError as exc:
        print(f"error: Catalog.validate() failed: {exc}", file=sys.stderr)
        return 1

    if args.check:
        # The committed file may come from a network build ("travelpayouts") while this check runs
        # offline ("fallback"): identical data (same digest) is not stale.
        try:
            existing = read_json(args.targets_out) or {}
        except ValueError:
            existing = {}
        old_source = existing.get("source") if isinstance(existing, dict) else None
        if isinstance(old_source, dict) and old_source.get("reference_digest") == result.targets["source"]["reference_digest"]:
            result.targets["source"]["reference"] = old_source.get("reference", ref.source)
    targets_text = render_targets(result.targets)
    airlines_text = render_airlines(result.airlines)
    if args.check:
        stale = [
            str(p)
            for p, text in ((args.targets_out, targets_text), (args.airlines_out, airlines_text))
            if not p.exists() or p.read_text(encoding="utf-8") != text
        ]
        if stale:
            print("stale: " + ", ".join(stale), file=sys.stderr)
            return 3
        print("catalog outputs are up to date")
        return 0

    wrote: list[str] = []
    if args.refresh_reference:
        changed = write_reference_subset(result.subset, args.reference_dir)
        wrote.append(f"reference  {args.reference_dir} ({len(changed)} file(s) changed)")
    for path, text in ((args.targets_out, targets_text), (args.airlines_out, airlines_text)):
        changed = write_text_if_changed(path, text)
        wrote.append(f"wrote      {path} ({'changed' if changed else 'unchanged'})")

    try:  # round-trip sanity check through the runtime loader
        load_catalog(args.targets_out, airlines_path=args.airlines_out).validate(
            expected_origins=settings.origins, master_path=args.master
        )
    except CatalogError as exc:
        print(f"error: written catalog failed validation: {exc}", file=sys.stderr)
        return 1

    _print_summary(result, master, wrote)
    shown = result.warnings if args.verbose else [w for w in result.warnings if w.startswith("origin ")]
    for w in shown:
        print(f"WARNING: {w}")
    hidden = len(result.warnings) - len(shown)
    if hidden:
        print(f"({hidden} more data warning(s); rerun with --verbose)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
