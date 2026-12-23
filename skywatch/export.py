"""Static dashboard bundles (ARCHITECTURE.md §9): the frontend contract.

``export_bundles`` writes three kinds of files under ``out_dir`` (normally ``web/public/data``):

* ``summary.json`` is the ``SummaryBundle``. It holds the settings the dashboard reads, the six home airports
  and their mean point, the calendar block, the global stats, one row per catalog nation and the globe.
* ``nations/{ISO2}.json`` is the ``NationBundle`` of one catalog nation. It holds the nation's cities, each with
  one trip per active slot of a trip type the city is eligible for, in slot order. A nation file holds no
  export timestamp, so an unchanged nation writes the same bytes. Nation files of nations that are not in the
  catalog are removed.
* ``telemetry.json`` is the telemetry document as it is passed in, with one run per line.

Every member of the TypeScript interfaces is always present, with ``null`` for a missing value. The files are
deterministic JSON and are written only when their bytes change.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .catalog import Catalog, City, Nation
from .config import Settings
from .engine import (
    EngineResult,
    ScoredTrip,
    best_status,
    is_gateway_nation,
    nation_coverage,
    pick_best_deal,
    pick_by_trip,
    pick_cheapest,
    pick_city_best,
)
from .geo import mean_point
from .jsonio import dumps_deterministic, write_text_if_changed
from .models import TRIP_TYPES, BundleMode, Fare, Flight, Offer, TripType
from .paths import web_paths
from .scoring import is_deal_tier, round_half_up
from .timeutil import iso_utc
from .trips import (
    WEEKDAY_NAMES,
    Slot,
    TripContext,
    TripRules,
    Window,
    active_slots,
    city_facts,
    slot_label,
    slot_options,
    trip_type_label,
)

log = logging.getLogger(__name__)

BUNDLE_SCHEMA_VERSION = 2
SUMMARY_BUDGET_BYTES = 1536 * 1024  # the budgets only warn (§9.8)
NATION_BUDGET_BYTES = 80 * 1024
TELEMETRY_BUDGET_BYTES = 250 * 1024
_BASELINE_KEYS = ("median", "p25", "min", "max", "sample_days")


# ---- views of one trip -----------------------------------------------------------------------------------
def _scores(trip: ScoredTrip) -> dict[str, Any]:
    return {
        "drop_pct": trip.drop_pct,
        "deal_score": trip.deal_score,
        "tier": trip.tier,
        "color": trip.color,
        "provisional_value_score": trip.provisional_value_score,
        "provisional_color": trip.provisional_color,
    }


def trip_ref(trip: ScoredTrip | None, catalog: Catalog) -> dict[str, Any] | None:
    """``TripRef`` of a trip with a fare; None when there is no trip or it has no fare."""
    if trip is None or trip.fare is None:
        return None
    fare = trip.fare
    return {
        "key": trip.key,
        "slot": trip.slot,
        "trip": trip.trip,
        "break_id": trip.break_id,
        "label": trip.label,
        "city": trip.city,
        "city_name": catalog.city(trip.city).name,
        "iso2": trip.iso2,
        "nation": catalog.nation(trip.iso2).name,
        "status": trip.status,
        "price_usd": fare.price_usd,
        "depart_date": fare.depart_date,
        "return_date": fare.return_date,
        "days": fare.days,
        "origin": fare.offer.origin,
        "stops": fare.offer.stops,
        "observed_at": fare.observed_at,
        "sample_days": trip.sample_days,
        "scores": _scores(trip),
    }


def flight_view(flight: Flight) -> dict[str, Any]:
    """``FlightView``: one direction, with local times."""
    return {
        "from": flight.origin,
        "to": flight.dest,
        "departs": flight.departs,
        "arrives": flight.arrives,
        "minutes": flight.minutes,
        "stops": list(flight.stops),
        "airlines": list(flight.airlines),
    }


def fare_view(fare: Fare) -> dict[str, Any]:
    """``FareView``: the current fare with its flights, its bags and its links."""
    offer, bags = fare.offer, fare.offer.bags
    return {
        "price_usd": fare.price_usd,
        "depart_date": fare.depart_date,
        "return_date": fare.return_date,
        "days": fare.days,
        "outbound": flight_view(offer.outbound),
        "inbound": flight_view(offer.inbound),
        "bags": None
        if bags is None
        else {
            "personal_item": bags.personal_item,
            "cabin_bag": bags.cabin_bag,
            "checked_bag": bags.checked_bag,
        },
        "source": fare.source,
        "observed_at": fare.observed_at,
        "booking_link": offer.link,
        "google_flights_link": fare.google_flights_link,
    }


def option_view(offer: Offer) -> dict[str, Any]:
    """``FareOption``: another offer of the same answer, which leaves on another day."""
    return {
        "price_usd": offer.price_usd,
        "depart_date": offer.depart_date,
        "return_date": offer.return_date,
        "days": offer.days,
        "origin": offer.origin,
        "stops": offer.stops,
        "booking_link": offer.link,
    }


def baseline_view(stats: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """``BaselineStats``: exactly the five members of the contract; None without prior days."""
    if not stats:
        return None
    return {key: stats[key] for key in _BASELINE_KEYS}


def sparkline(series: Mapping[str, int], run_day: str, days: int) -> dict[str, Any] | None:
    """``Sparkline``: the daily values of the consecutive UTC days that end on ``run_day``.

    At most ``days`` values, the leading days without a value removed; None when no day has a value.
    """
    end = date.fromisoformat(run_day)
    start = end - timedelta(days=days - 1)
    values = [series.get((start + timedelta(days=i)).isoformat()) for i in range(days)]
    first = next((i for i, value in enumerate(values) if value is not None), None)
    if first is None:
        return None
    return {"start": (start + timedelta(days=first)).isoformat(), "values": values[first:]}


def trip_detail(trip: ScoredTrip, settings: Settings, run_day: str, *, is_best: bool) -> dict[str, Any]:
    """``TripDetail``: one trip of a city."""
    return {
        "key": trip.key,
        "slot": trip.slot,
        "trip": trip.trip,
        "break_id": trip.break_id,
        "label": trip.label,
        "status": trip.status,
        "no_data_reason": trip.no_data_reason,
        "fare": None if trip.fare is None else fare_view(trip.fare),
        "alternatives": [option_view(offer) for offer in trip.alternatives],
        "baseline": baseline_view(trip.baseline),
        "sample_days": trip.sample_days,
        "required_days": settings.history.min_baseline_days,
        "scores": _scores(trip),
        "is_best": is_best,
        "sparkline": sparkline(trip.series, run_day, settings.history.sparkline_days),
        "checked_at": trip.checked_at,
        "max_travel_minutes": trip.max_travel_minutes,
        "self_transfer": trip.self_transfer,
    }


# ---- settings and calendar -------------------------------------------------------------------------------
def settings_block(settings: Settings) -> dict[str, Any]:
    """``SummarySettings``: the settings the dashboard reads."""
    return {
        "origins": list(settings.origins),
        "home_areas": [list(area) for area in settings.home_areas],
        "horizon_days": settings.search.horizon_days,
        "first_day_from_hour": settings.trips.first_day_from_hour,
        "searches_per_scrape": settings.kiwi.max_requests_per_run,
        "fare_ttl_hours": settings.state.fare_ttl_hours,
        "min_baseline_days": settings.history.min_baseline_days,
        "alert_min_drop_pct": settings.alerts.min_drop_pct,
        "clamp_pct": settings.scoring.clamp_pct,
        "cadence_hours": settings.schedule.cadence_hours,
        "cron": settings.schedule.cron,
        "dashboard_url": settings.dashboard_url,
    }


def _trip_type_info(trip_type: TripType, rules: TripRules) -> dict[str, Any]:
    weekday: str | None = None
    if trip_type == "long_weekend":
        weekday = WEEKDAY_NAMES[rules.long_weekend.depart_weekday]
        days_min = days_max = rules.long_weekend.nights + 1
    else:
        rule = rules.break_8 if trip_type == "break_8" else rules.break_11
        days_min, days_max = rule.days_min, rule.days_max
    return {
        "trip": trip_type,
        "label": trip_type_label(trip_type, rules),
        "enabled": rules.enabled(trip_type),
        "depart_weekday": weekday,
        "days_min": days_min,
        "days_max": days_max,
        "max_travel_minutes": rules.limit_out(trip_type),
        "return_max_travel_minutes": rules.limit_back(trip_type),
    }


def _window_view(window: Window) -> dict[str, Any]:
    return {
        "id": window.id,
        "name": window.name,
        "first_day": window.first_day.isoformat(),
        "last_day": window.last_day.isoformat(),
        "days": window.days,
    }


def _slot_info(slot: Slot, ctx: TripContext) -> dict[str, Any]:
    options = slot_options(slot, ctx)
    return {
        "id": slot.id,
        "trip": slot.trip_type,
        "break_id": slot.break_id,
        "label": slot_label(slot, ctx),
        "first_depart": min(depart for depart, _ in options).isoformat(),
        "last_return": max(ret for _, ret in options).isoformat(),
        "options": len(options),
    }


def calendar_block(settings: Settings, ctx: TripContext) -> dict[str, Any]:
    """``CalendarBlock``: the trip rules and the calendar of the settings, and the slots active on ``ctx.today``."""
    calendar = settings.calendar
    return {
        "name": calendar.name,
        "today": ctx.today.isoformat(),
        "first_depart": ctx.first_depart.isoformat(),
        "last_return": ctx.last_return.isoformat(),
        "trip_types": [_trip_type_info(trip_type, settings.trips) for trip_type in TRIP_TYPES],
        "terms": [_window_view(window) for window in calendar.terms],
        "breaks": [_window_view(window) for window in calendar.breaks],
        "blackouts": [_window_view(window) for window in calendar.blackouts],
        "note": calendar.note,
        "slots": [_slot_info(slot, ctx) for slot in active_slots(ctx)],
    }


def _city_gateway_note(nation: Nation) -> str | None:
    return next((city.gateway_note for city in nation.cities if city.is_gateway and city.gateway_note), None)


# ---- bundles ---------------------------------------------------------------------------------------------
class BundleBuilder:
    """Builds every bundle object of one export from an ``EngineResult`` (pure; no I/O)."""

    def __init__(self, settings: Settings, catalog: Catalog, result: EngineResult, *, mode: BundleMode) -> None:
        self.settings = settings
        self.catalog = catalog
        self.result = result
        self.mode = mode
        # EngineResult.trips is in catalog order, so each city's list is in slot order.
        self.city_trips: dict[str, list[ScoredTrip]] = {city.code: [] for city in catalog.cities()}
        for trip in result.trips.values():
            self.city_trips[trip.city].append(trip)
        self.city_best = {code: pick_city_best(trips) for code, trips in self.city_trips.items()}
        self.facts = {city.code: city_facts(city, catalog.origins, settings.trips) for city in catalog.cities()}

    def nation_trips(self, nation: Nation) -> list[ScoredTrip]:
        """The trips of the nation's cities, in catalog order."""
        return [trip for city in nation.cities for trip in self.city_trips[city.code]]

    def nation_summary(self, nation: Nation) -> dict[str, Any]:
        """``NationSummary``: one directory row, also the header of the nation bundle."""
        trips = self.nation_trips(nation)
        with_fares = [trip for trip in trips if trip.fare is not None]
        return {
            "iso2": nation.iso2,
            "name": nation.name,
            "region": nation.region,
            "continent": nation.continent,
            "centroid": {"lat": nation.centroid_lat, "lon": nation.centroid_lon},
            "is_gateway": is_gateway_nation(nation),
            "gateway_note": nation.gateway_note or _city_gateway_note(nation),
            "restricted": nation.restricted,
            "restriction_note": nation.restriction_note,
            "coverage": nation_coverage(trips),
            "city_count": len(nation.cities),
            "cities": [city.code for city in nation.cities],
            "trips_total": len(trips),
            "trips_with_fares": len(with_fares),
            "trips_verified": sum(1 for trip in trips if trip.status == "VERIFIED"),
            "warmup_days": max((trip.sample_days for trip in with_fares), default=0),
            "cheapest": trip_ref(pick_cheapest(trips), self.catalog),
            "best_deal": trip_ref(pick_best_deal(trips), self.catalog),
            "by_trip": {trip_type: trip_ref(best, self.catalog) for trip_type, best in pick_by_trip(trips).items()},
        }

    def origins(self) -> list[dict[str, Any]]:
        """``OriginInfo`` of the six home airports, in settings.origins order."""
        out = []
        class_day_hours = dict(self.settings.trips.class_day_from_hour)
        for code in self.settings.origins:
            origin = self.catalog.origin(code)
            out.append(
                {
                    "iata": origin.iata,
                    "name": origin.name,
                    "short_name": origin.short_name,
                    "metro": origin.metro,
                    "lat": origin.lat,
                    "lon": origin.lon,
                    "class_day_from_hour": class_day_hours.get(code),
                }
            )
        return out

    def home(self) -> dict[str, float]:
        """The mean point of the six home airports, 4 decimals: every globe arc starts here."""
        origins = [self.catalog.origin(code) for code in self.settings.origins]
        lat, lon = mean_point((origin.lat, origin.lon) for origin in origins)
        return {"lat": round_half_up(lat, 4), "lon": round_half_up(lon, 4)}

    def global_stats(self) -> dict[str, Any]:
        """``GlobalStats``: the coverage counters of the engine and the picks over all trips."""
        coverage = self.result.coverage
        trips = list(self.result.trips.values())
        verified = [trip for trip in trips if trip.status == "VERIFIED"]
        min_drop = self.settings.alerts.min_drop_pct
        return {
            "nations_total": coverage["nations_total"],
            "cities_total": coverage["cities_total"],
            "trips_total": coverage["trips_total"],
            "trips_with_fares": coverage["trips_with_fares"],
            "trips_verified": coverage["trips_verified"],
            "trips_warming": coverage["trips_warming"],
            "nations_live": coverage["live"],
            "nations_warming": coverage["warming_up"],
            "nations_no_data": coverage["no_data"],
            "nations_gateway": coverage["gateway_mapped"],
            "baseline_maturity_pct": self.result.baseline_maturity_pct,
            "deals_count": sum(1 for trip in verified if is_deal_tier(trip.tier)),
            "alert_grade_count": sum(1 for trip in verified if trip.drop_pct is not None and trip.drop_pct >= min_drop),
            "cheapest": trip_ref(pick_cheapest(trips), self.catalog),
            "best_deal": trip_ref(pick_best_deal(trips), self.catalog),
        }

    def globe(self) -> dict[str, Any]:
        """``Globe``: one point per catalog city and one arc per trip with a fare, in catalog order."""
        points: list[dict[str, Any]] = []
        arcs: list[dict[str, Any]] = []
        for city in self.catalog.cities():
            trips = self.city_trips[city.code]
            best = self.city_best[city.code]
            points.append(
                {
                    "city": city.code,
                    "city_name": city.name,
                    "iso2": city.iso2,
                    "nation": self.catalog.nation(city.iso2).name,
                    "lat": city.lat,
                    "lon": city.lon,
                    "is_gateway": city.is_gateway,
                    "eligible": list(self.facts[city.code].eligible),
                    "status": best_status(trips),
                    "best": trip_ref(best, self.catalog),
                }
            )
            for trip in trips:
                ref = trip_ref(trip, self.catalog)
                if ref is not None:
                    arcs.append({**ref, "is_city_best": trip is best})
        return {"points": points, "arcs": arcs}

    def summary(self, *, now: datetime) -> dict[str, Any]:
        """``SummaryBundle``; ``generated_at`` is ``now``, the start of the run that exports."""
        return {
            "schema_version": BUNDLE_SCHEMA_VERSION,
            "mode": self.mode,
            "generated_at": iso_utc(now),
            "settings": settings_block(self.settings),
            "origins": self.origins(),
            "home": self.home(),
            "calendar": calendar_block(self.settings, self.result.ctx),
            "stats": self.global_stats(),
            "nations": [self.nation_summary(nation) for nation in self.catalog.nations],
            "globe": self.globe(),
        }

    def city_detail(self, city: City) -> dict[str, Any]:
        """``CityDetail``: one watched city and its trips in slot order."""
        trips = self.city_trips[city.code]
        best = self.city_best[city.code]
        facts = self.facts[city.code]
        return {
            "code": city.code,
            "name": city.name,
            "lat": city.lat,
            "lon": city.lon,
            "airports": list(city.airports),
            "is_gateway": city.is_gateway,
            "gateway_note": city.gateway_note,
            "located_in_iso2": city.located_in_iso2,
            "distance_km": round_half_up(facts.distance_km, 1),
            "min_travel_minutes": facts.min_travel_minutes,
            "eligible": list(facts.eligible),
            "status": best_status(trips),
            "best": trip_ref(best, self.catalog),
            "trips": [trip_detail(trip, self.settings, self.result.run_day, is_best=trip is best) for trip in trips],
        }

    def nation_bundle(self, nation: Nation) -> dict[str, Any]:
        """``NationBundle``: no export timestamp, so an unchanged nation writes the same bytes."""
        return {
            "schema_version": BUNDLE_SCHEMA_VERSION,
            "mode": self.mode,
            "nation": self.nation_summary(nation),
            "cities": [self.city_detail(city) for city in nation.cities],
        }


# ---- writer ----------------------------------------------------------------------------------------------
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
    telemetry_doc: Mapping[str, Any],
    *,
    out_dir: Path,
    mode: BundleMode,
    now: datetime,
) -> dict[str, int]:
    """Write every web bundle; returns ``{"files_written", "files_unchanged", "files_removed"}``.

    ``now`` is the start of the run that exports. ``telemetry.json`` gets the bytes that ``save_telemetry``
    writes for ``telemetry_doc``.
    """
    web = web_paths(out_dir)
    builder = BundleBuilder(settings, catalog, result, mode=mode)
    counts = {"files_written": 0, "files_unchanged": 0, "files_removed": 0}

    wanted: set[str] = set()
    for nation in catalog.nations:
        path = web.nation(nation.iso2)
        wanted.add(path.name)
        _write(path, builder.nation_bundle(nation), ("cities",), NATION_BUDGET_BYTES, counts)
    _write(web.summary, builder.summary(now=now), ("nations", "origins"), SUMMARY_BUDGET_BYTES, counts)
    _write(web.telemetry, dict(telemetry_doc), ("runs",), TELEMETRY_BUDGET_BYTES, counts)

    for orphan in sorted(web.nations_dir.glob("*.json")):
        if orphan.name not in wanted:
            orphan.unlink()
            counts["files_removed"] += 1
    log.info(
        "export: %d written, %d unchanged, %d removed (%s)",
        counts["files_written"], counts["files_unchanged"], counts["files_removed"], web.root,
    )
    return counts
