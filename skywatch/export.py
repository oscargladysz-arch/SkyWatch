"""Static dashboard bundles (ARCHITECTURE.md §9): the frontend contract.

Writes under ``out_dir`` (normally ``web/public/data``):

* ``summary.json``: ``SummaryBundle`` (167 nations, globe points/arcs, global stats);
* ``nations/{ISO2}.json``: one ``NationBundle`` per nation (every city, exactly 6 routes each, in
  ``settings.origins`` order). Nation files contain **no export timestamps**, so unchanged nations
  never churn git; orphan nation files are removed;
* ``telemetry.json``: the ``TelemetryDoc`` exactly as passed in (one run per line).

Every key of the TypeScript interfaces is always present (``null`` when absent). Writes are
deterministic and write-only-if-changed (``skywatch.jsonio.write_json``).
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .catalog import Catalog, City, Nation
from .config import Settings
from .engine import (
    EngineResult,
    ScoredRoute,
    best_status,
    is_gateway_nation,
    nation_coverage,
    pick_best_deal,
    pick_cheapest,
    pick_city_best,
)
from .jsonio import dumps_deterministic, write_text_if_changed
from .models import BundleMode, Fare, route_key
from .paths import web_paths
from .scoring import is_deal_tier
from .timeutil import iso_utc, today_utc

log = logging.getLogger(__name__)

BUNDLE_SCHEMA_VERSION = 1
SUMMARY_BUDGET_BYTES = 1536 * 1024  # ≈1.1 MB at 100% route coverage; ~70–110 KB gzipped on Pages
NATION_BUDGET_BYTES = 80 * 1024
TELEMETRY_BUDGET_BYTES = 250 * 1024


# --------------------------------------------------------------------------- small views
def _scores(r: ScoredRoute) -> dict[str, Any]:
    return {
        "drop_pct": r.drop_pct,
        "deal_score": r.deal_score,
        "tier": r.tier,
        "color": r.color,
        "provisional_value_score": r.provisional_value_score,
        "provisional_color": r.provisional_color,
    }


def route_ref(r: ScoredRoute | None, catalog: Catalog) -> dict[str, Any] | None:
    """``RouteRef`` for a route with a current fare (None otherwise)."""
    if r is None or r.fare is None:
        return None
    city = catalog.city(r.city)
    nation = catalog.nation(city.iso2)
    return {
        **_scores(r),
        "key": r.key,
        "origin": r.origin,
        "city": city.code,
        "city_name": city.name,
        "iso2": nation.iso2,
        "nation": nation.name,
        "status": r.status,
        "window": r.fare.window,
        "price_usd": r.fare.price_usd,
        "depart_date": r.fare.depart_date,
        "return_date": r.fare.return_date,
        "nights": r.fare.nights,
        "sample_days": r.sample_days,
    }


def fare_view(fare: Fare, catalog: Catalog) -> dict[str, Any]:
    """``FareView``."""
    return {
        "price_usd": fare.price_usd,
        "depart_date": fare.depart_date,
        "return_date": fare.return_date,
        "nights": fare.nights,
        "window": fare.window,
        "weekday_match": bool(fare.weekday_match),
        "airline": fare.airline,
        "airline_name": catalog.airline_name(fare.airline),
        "stops": fare.stops,
        "duration_minutes": fare.duration_minutes,
        "dest_airport": fare.dest_airport,
        "source": fare.source,
        "found_at": fare.found_at,
        "observed_at": fare.observed_at,
        "google_flights_link": fare.google_flights_link,
        "aviasales_link": fare.aviasales_link,
    }


def baseline_view(stats: dict[str, Any] | None) -> dict[str, Any] | None:
    """``BaselineStats`` (exactly the five contract keys)."""
    if not stats:
        return None
    return {k: stats[k] for k in ("median", "p25", "min", "max", "sample_days")}


def sparkline(series: dict[str, int], run_day: str, days: int) -> dict[str, Any] | None:
    """``Sparkline``: daily lowest prices for consecutive UTC days ending on ``run_day``.

    At most ``days`` values; leading nulls are trimmed; None when no day in range has a price.
    """
    if days < 1 or not series:
        return None
    end = date.fromisoformat(run_day)
    start = end - timedelta(days=days - 1)
    values = [series.get((start + timedelta(days=i)).isoformat()) for i in range(days)]
    first = next((i for i, v in enumerate(values) if v is not None), None)
    if first is None:
        return None
    return {"start": (start + timedelta(days=first)).isoformat(), "values": values[first:]}


def globe_arc(r: ScoredRoute, *, is_city_best: bool) -> dict[str, Any]:
    """``GlobeArc`` (only for routes with a current fare)."""
    assert r.fare is not None
    return {
        **_scores(r),
        "key": r.key,
        "origin": r.origin,
        "city": r.city,
        "iso2": r.iso2,
        "status": r.status,
        "window": r.fare.window,
        "price_usd": r.fare.price_usd,
        "depart_date": r.fare.depart_date,
        "return_date": r.fare.return_date,
        "nights": r.fare.nights,
        "stops": r.fare.stops,
        "airline": r.fare.airline,
        "sample_days": r.sample_days,
        "is_city_best": is_city_best,
    }


def _no_data_route(origin: str, city: City) -> ScoredRoute:
    """Placeholder for a catalog route missing from the engine result (keeps bundles complete)."""
    return ScoredRoute(
        key=route_key(origin, city.code), origin=origin, city=city.code, iso2=city.iso2, status="NO_DATA",
        fare=None, fresh=False, baseline=None, sample_days=0, drop_pct=None, deal_score=None, tier=None,
        color=None, provisional_value_score=None, provisional_color=None, series={},
    )


# --------------------------------------------------------------------------- bundle builder
class BundleBuilder:
    """Builds every bundle object from one ``EngineResult`` (pure; no I/O)."""

    def __init__(
        self, settings: Settings, catalog: Catalog, result: EngineResult, *, mode: BundleMode, run_day: str
    ) -> None:
        self.settings = settings
        self.catalog = catalog
        self.result = result
        self.mode = mode
        self.run_day = run_day
        self.origins = tuple(settings.origins)
        missing = 0
        # city code -> its routes in settings.origins order
        self.city_routes: dict[str, list[ScoredRoute]] = {}
        for city in catalog.cities():
            routes = []
            for origin in self.origins:
                r = result.routes.get(route_key(origin, city.code))
                if r is None:
                    missing += 1
                    r = _no_data_route(origin, city)
                routes.append(r)
            self.city_routes[city.code] = routes
        if missing:
            log.warning("export: %d catalog routes missing from the engine result; exported as NO_DATA", missing)
        self.city_best: dict[str, ScoredRoute | None] = {
            code: pick_city_best(routes) for code, routes in self.city_routes.items()
        }
        self._nation_summaries: dict[str, dict[str, Any]] = {}

    # ---- helpers -----------------------------------------------------------------------
    def nation_routes(self, nation: Nation) -> list[ScoredRoute]:
        return [r for c in nation.cities for r in self.city_routes[c.code]]

    def all_routes(self) -> list[ScoredRoute]:
        return [r for c in self.catalog.cities() for r in self.city_routes[c.code]]

    def is_city_best(self, r: ScoredRoute) -> bool:
        best = self.city_best.get(r.city)
        return best is not None and r.fare is not None and best.key == r.key

    # ---- §9.1 ----------------------------------------------------------------------------
    def nation_summary(self, nation: Nation) -> dict[str, Any]:
        cached = self._nation_summaries.get(nation.iso2)
        if cached is not None:
            return cached
        routes = self.nation_routes(nation)
        with_fares = [r for r in routes if r.fare is not None]
        cheapest = pick_cheapest(routes)
        best = pick_best_deal(routes)
        best_origin = (best or cheapest).origin if (best or cheapest) else None
        summary = {
            "iso2": nation.iso2,
            "name": nation.name,
            "region": nation.region,
            "continent": nation.continent,
            "centroid": {"lat": nation.centroid_lat, "lon": nation.centroid_lon},
            "is_gateway": is_gateway_nation(nation),
            "gateway_note": nation.gateway_note or _city_gateway_note(nation),
            "restricted": nation.restricted,
            "restriction_note": nation.restriction_note,
            "coverage": nation_coverage(routes),
            "city_count": len(nation.cities),
            "cities": [c.code for c in nation.cities],
            "routes_total": len(routes),
            "routes_with_fares": len(with_fares),
            "routes_verified": sum(1 for r in routes if r.status == "VERIFIED"),
            "warmup_days": max((r.sample_days for r in with_fares), default=0),
            "cheapest": route_ref(cheapest, self.catalog),
            "best_deal": route_ref(best, self.catalog),
            "best_origin": best_origin,
        }
        self._nation_summaries[nation.iso2] = summary
        return summary

    def settings_block(self) -> dict[str, Any]:
        s = self.settings
        return {
            "origins": list(self.origins),
            "nights_min": s.search.nights_min,
            "nights_max": s.search.nights_max,
            "flex_enabled": s.search.flex.enabled,
            "flex_nights_min": s.search.flex.nights_min,
            "flex_nights_max": s.search.flex.nights_max,
            "min_baseline_days": s.history.min_baseline_days,
            "alert_min_drop_pct": s.alerts.min_drop_pct,
            "clamp_pct": s.scoring.clamp_pct,
            "cadence_hours": s.schedule.cadence_hours,
            "cron": s.schedule.cron,
            "dashboard_url": s.dashboard_url,
        }

    def origins_block(self) -> list[dict[str, Any]]:
        out = []
        for code in self.origins:
            o = self.catalog.origin(code)
            out.append(
                {"iata": o.iata, "name": o.name, "short_name": o.short_name, "metro": o.metro, "lat": o.lat, "lon": o.lon}
            )
        return out

    def global_stats(self) -> dict[str, Any]:
        routes = self.all_routes()
        nations = [self.nation_summary(n) for n in self.catalog.nations]
        min_drop = float(self.settings.alerts.min_drop_pct)
        with_fares = sum(1 for r in routes if r.fare is not None)
        verified = sum(1 for r in routes if r.status == "VERIFIED")
        return {
            "nations_total": len(nations),
            "cities_total": len(self.catalog.cities()),
            "routes_total": len(routes),
            "routes_with_fares": with_fares,
            "routes_verified": verified,
            "routes_warming": sum(1 for r in routes if r.status == "WARMING_UP"),
            "nations_live": sum(1 for n in nations if n["coverage"] == "LIVE"),
            "nations_warming": sum(1 for n in nations if n["coverage"] == "WARMING_UP"),
            "nations_no_data": sum(1 for n in nations if n["coverage"] == "NO_DATA"),
            "nations_gateway": sum(1 for n in nations if n["is_gateway"]),
            "baseline_maturity_pct": self.result.baseline_maturity_pct,
            "deals_count": sum(1 for r in routes if r.status == "VERIFIED" and is_deal_tier(r.tier)),
            "alert_grade_count": sum(
                1
                for r in routes
                if r.status == "VERIFIED"
                and r.fare is not None
                and r.fare.window == "strict"
                and r.drop_pct is not None
                and r.drop_pct >= min_drop
            ),
            "cheapest": route_ref(pick_cheapest(routes), self.catalog),
            "best_deal": route_ref(pick_best_deal(routes), self.catalog),
        }

    def globe(self) -> dict[str, Any]:
        points = []
        arcs = []
        for city in self.catalog.cities():
            routes = self.city_routes[city.code]
            nation = self.catalog.nation(city.iso2)
            points.append(
                {
                    "city": city.code,
                    "city_name": city.name,
                    "iso2": nation.iso2,
                    "nation": nation.name,
                    "lat": city.lat,
                    "lon": city.lon,
                    "is_gateway": city.is_gateway,
                    "status": best_status(routes),
                    "best": route_ref(self.city_best[city.code], self.catalog),
                }
            )
            arcs.extend(globe_arc(r, is_city_best=self.is_city_best(r)) for r in routes if r.fare is not None)
        return {"points": points, "arcs": arcs}

    def summary(self, *, generated_at: str) -> dict[str, Any]:
        return {
            "schema_version": BUNDLE_SCHEMA_VERSION,
            "mode": self.mode,
            "generated_at": generated_at,
            "settings": self.settings_block(),
            "origins": self.origins_block(),
            "stats": self.global_stats(),
            "nations": [self.nation_summary(n) for n in self.catalog.nations],
            "globe": self.globe(),
        }

    # ---- §9.2 ----------------------------------------------------------------------------
    def route_detail(self, r: ScoredRoute) -> dict[str, Any]:
        return {
            **_scores(r),
            "key": r.key,
            "origin": r.origin,
            "city": r.city,
            "status": r.status,
            "fare": fare_view(r.fare, self.catalog) if r.fare is not None else None,
            "baseline": baseline_view(r.baseline),
            "sample_days": r.sample_days,
            "required_days": self.settings.history.min_baseline_days,
            "is_best": self.is_city_best(r),
            "sparkline": sparkline(r.series, self.run_day, self.settings.history.sparkline_days),
        }

    def city_detail(self, city: City) -> dict[str, Any]:
        routes = self.city_routes[city.code]
        return {
            "code": city.code,
            "name": city.name,
            "lat": city.lat,
            "lon": city.lon,
            "airports": list(city.airports),
            "is_gateway": city.is_gateway,
            "gateway_note": city.gateway_note,
            "located_in_iso2": city.located_in_iso2,
            "status": best_status(routes),
            "best": route_ref(self.city_best[city.code], self.catalog),
            "routes": [self.route_detail(r) for r in routes],
        }

    def nation_bundle(self, nation: Nation) -> dict[str, Any]:
        return {
            "schema_version": BUNDLE_SCHEMA_VERSION,
            "mode": self.mode,
            "nation": self.nation_summary(nation),
            "cities": [self.city_detail(c) for c in nation.cities],
        }


def _city_gateway_note(nation: Nation) -> str | None:
    return next((c.gateway_note for c in nation.cities if c.is_gateway and c.gateway_note), None)


# --------------------------------------------------------------------------- writer
def _write(path: Path, obj: Any, expand_keys: tuple[str, ...], budget: int, counts: dict[str, int]) -> None:
    text = dumps_deterministic(obj, expand_keys=expand_keys)
    size = len(text.encode("utf-8"))
    if size > budget:
        log.warning("export: %s is %.1f KB, over its %.0f KB budget", path.name, size / 1024, budget / 1024)
    if write_text_if_changed(path, text):
        counts["files_written"] += 1
    else:
        counts["files_unchanged"] += 1


def export_bundles(
    settings: Settings,
    catalog: Catalog,
    result: EngineResult,
    telemetry_doc: dict[str, Any],
    *,
    out_dir: Path,
    mode: BundleMode,
    now: datetime,
) -> dict[str, int]:
    """Write all web bundles; returns ``{"files_written", "files_unchanged", "files_removed"}``."""
    web = web_paths(out_dir)
    run_day = result.run_day or today_utc(now)
    builder = BundleBuilder(settings, catalog, result, mode=mode, run_day=run_day)
    counts = {"files_written": 0, "files_unchanged": 0, "files_removed": 0}

    wanted: set[str] = set()
    for nation in catalog.nations:
        path = web.nation(nation.iso2)
        wanted.add(path.name)
        _write(path, builder.nation_bundle(nation), ("cities",), NATION_BUDGET_BYTES, counts)
    _write(web.summary, builder.summary(generated_at=iso_utc(now)), ("nations", "origins"), SUMMARY_BUDGET_BYTES, counts)
    if telemetry_doc is not None:
        _write(web.telemetry, telemetry_doc, ("runs",), TELEMETRY_BUDGET_BYTES, counts)
    else:
        log.warning("export: no telemetry document; telemetry.json left untouched")

    if web.nations_dir.is_dir():
        for orphan in sorted(web.nations_dir.glob("*.json")):
            if orphan.name not in wanted:
                orphan.unlink()
                counts["files_removed"] += 1
    log.info(
        "export: %d written, %d unchanged, %d removed (%s)",
        counts["files_written"], counts["files_unchanged"], counts["files_removed"], web.root,
    )
    return counts
