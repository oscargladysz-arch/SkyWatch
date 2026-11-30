"""``--seed-demo``: realistic synthetic data so the dashboard works before any API key exists.

No network. Writes only ``data_dir`` (default ``data/demo/seed/``, wiped first) and ``web_out``
(default ``web/public/data/``, bundles with ``mode: "demo"``). The live ``data/`` dir is refused.

Steps (ARCHITECTURE.md §13):
1. Synthesize prior-day daily-lowest series (strict + some flex) for every planned route and
   write ``history/route_baselines.json`` through Agent 2's ``BaselineStore`` / ``save_baselines``.
2. Synthesize ``runs - 1`` prior runs by driving Agent 1's ``TelemetryRecorder`` (so the shape is
   exactly §9.3): realistic latencies, SerpApi quota use, rare errors, one DEGRADED run with 429s.
3. Feed today's synthetic fares (``source: "demo"``) as an ``IngestResult`` through the real
   ``engine.process_run(send_alerts=False, mode="demo")``.
4. ``TelemetryRecorder.finalize`` -> ``save_telemetry`` -> ``export_bundles(mode="demo")``.

Realism: distance-based prices (``skywatch.demo.pricing``), per-origin multipliers, remote-island and
Africa premiums, mean-reverting daily walks + weekly seasonality + slow trends, today's drops
spread over every tier (including >= 30 % STEALs), NO_DATA nations (KP YE SY LY AF SS ER SO + tiny
Pacific islands), a slice of WARMING_UP nations (1-6 prior days), missing airport routes and
flex-only routes for remote islands. Fully deterministic for a given ``seed`` and ``now``.
"""

from __future__ import annotations

import bisect
import logging
import math
import random
import statistics
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from ..catalog import Catalog
from ..config import Secrets, Settings
from ..links import google_flights_link
from ..models import Fare, IngestResult, route_key
from ..paths import DATA_DIR, DEMO_DATA_DIR, is_live_data_dir, state_paths
from ..timeutil import ensure_utc, iso_utc
from .pricing import (
    PACIFIC_MICROSTATES,
    REMOTE_ISLANDS,
    base_fare,
    next_weekday,
    normal,
    one_way_minutes,
    pick_carrier,
    route_distance_km,
    signed,
    typical_stops,
    unit,
)

log = logging.getLogger(__name__)

DEFAULT_DEMO_SEED = 1337

#: No fares at all: sanctions / conflict zones and the tiniest Pacific islands.
NO_DATA_NATIONS: tuple[str, ...] = ("KP", "YE", "SY", "LY", "AF", "SS", "ER", "SO", "TV", "NR", "KI")
#: Sparse markets from which a slice of WARMING_UP nations (1-6 prior days) is drawn.
WARMING_POOL: tuple[str, ...] = (
    "TD", "CF", "GQ", "BI", "KM", "ST", "TL", "SB", "VU", "TO", "FM", "MH", "PW", "BT", "TM", "TJ",
    "GW", "GN", "SL", "LR", "NE", "ML", "MR", "DJ", "CD", "CG", "GA", "MW", "LS", "SZ", "BF", "TG",
    "BJ", "HT", "SR", "GY", "BN", "MN", "KG", "WS", "PG", "LA", "MM", "MD",
)  # fmt: skip
WARMING_NATIONS = 14
#: Remote islands where most routes only have 6-7 night (flex) itineraries.
FLEX_HEAVY: frozenset[str] = PACIFIC_MICROSTATES | {"PG", "TL", "KM", "ST", "SC"}

#: Today's drop vs the prior median for VERIFIED routes: (weight, low %, high %). Ranges stay clear
#: of the tier edges (§7.4) so integer rounding of the price never flips a tier.
TIER_MIX: tuple[tuple[float, float, float], ...] = (
    (0.04, 31.0, 44.0),  # STEAL
    (0.07, 16.0, 28.5),  # GREAT_DEAL
    (0.13, 6.0, 14.0),  # GOOD_DEAL
    (0.44, -4.0, 4.0),  # TYPICAL
    (0.22, -18.5, -6.0),  # ABOVE_AVG
    (0.10, -35.0, -21.0),  # OVERPRICED
)

#: (departure weekday, nights) patterns; weekdays Mon=0 ... Sun=6.
STRICT_PATTERNS: tuple[tuple[int, int], ...] = ((3, 4), (4, 3), (3, 5), (4, 4), (3, 3), (4, 5), (5, 3))
FLEX_PATTERNS: tuple[tuple[int, int], ...] = ((4, 7), (3, 6), (5, 7), (4, 6))


@dataclass(slots=True)
class RoutePlan:
    """What the synthetic world holds for one route."""

    key: str
    origin: str
    city: str
    iso2: str
    prior_days: int  # days of history before today (0 = none)
    has_fare: bool  # a current fare today
    flex_only: bool
    gaps: bool  # occasional missing days in the history
    series: dict[str, dict[str, int]] = field(default_factory=dict)  # window -> {day: price}

    @property
    def primary_window(self) -> str:
        return "flex" if self.flex_only else "strict"


# --------------------------------------------------------------------------- guards
def _guard(data_dir: Path) -> None:
    resolved = Path(data_dir).resolve()
    if is_live_data_dir(resolved) or (
        resolved.is_relative_to(DATA_DIR.resolve()) and not resolved.is_relative_to(DEMO_DATA_DIR.resolve())
    ):
        raise ValueError(f"seed_demo refuses {resolved}: never write demo data into the live dir {DATA_DIR}")


def _wipe_state(data_dir: Path) -> list[Path]:
    removed = []
    for path in state_paths(data_dir).all():
        if path.is_file():
            path.unlink()
            removed.append(path)
    return removed


# --------------------------------------------------------------------------- planning
def plan_routes(settings: Settings, catalog: Catalog, *, seed: int, days: int) -> dict[str, RoutePlan]:
    """Decide, deterministically, which routes have history / a fare today (catalog order)."""
    iso_codes = {n.iso2 for n in catalog.nations}
    no_data = {iso for iso in NO_DATA_NATIONS if iso in iso_codes}
    pool = sorted(iso for iso in WARMING_POOL if iso in iso_codes and iso not in no_data)
    warming = set(random.Random(f"{seed}|warming-nations").sample(pool, min(WARMING_NATIONS, len(pool))))
    gaps = days >= 21
    plans: dict[str, RoutePlan] = {}
    for nation in catalog.nations:
        nation_plans: list[RoutePlan] = []
        for city in nation.cities:
            for code in settings.origins:
                key = route_key(code, city.code)
                km = route_distance_km(catalog.origin(code), city)
                flex_only = nation.iso2 in FLEX_HEAVY and unit(seed, "flex-only", key) < 0.7
                plan = RoutePlan(key, code, city.code, nation.iso2, 0, False, flex_only, gaps)
                if nation.iso2 not in no_data:
                    p_missing = 0.06
                    if code == "DCA" and km > 8000:
                        p_missing += 0.12
                    if nation.iso2 in PACIFIC_MICROSTATES:
                        p_missing += 0.25
                    elif nation.iso2 in REMOTE_ISLANDS:
                        p_missing += 0.10
                    if unit(seed, "missing", key) >= p_missing:
                        if nation.iso2 in warming:
                            plan.prior_days, plan.has_fare = 1 + int(unit(seed, "warm-days", key) * 6), True
                        elif unit(seed, "new-route", key) < 0.04:  # brand-new route: 0-6 prior days
                            plan.prior_days, plan.has_fare = int(unit(seed, "new-days", key) * 7), True
                        elif unit(seed, "dropped", key) < 0.03:  # history, but no current fare today
                            plan.prior_days, plan.has_fare = days, False
                        else:
                            plan.prior_days, plan.has_fare = days, True
                nation_plans.append(plan)
        if nation.iso2 not in no_data and not any(p.has_fare for p in nation_plans):
            first = nation_plans[0]  # every non-NO_DATA nation keeps at least one fare
            first.has_fare = True
            first.prior_days = 1 + int(unit(seed, "warm-days", first.key) * 6) if nation.iso2 in warming else days
        for p in nation_plans:
            plans[p.key] = p
    return plans


def synth_series(base: float, today: date, n_days: int, *, seed: int, key: str, gaps: bool) -> dict[str, int]:
    """Daily-lowest prices for the ``n_days`` days before ``today``.

    Mean-reverting random walk (AR(1), bounded +-14 %) x weekly seasonality (2-5 %) x a slow trend
    (+-8 % across the window). Days older than a week are occasionally missing when ``gaps``.
    """
    if n_days <= 0:
        return {}
    amp = 0.02 + 0.03 * unit(seed, "amp", key)
    phase = 7.0 * unit(seed, "phase", key)
    trend = 0.08 * signed(seed, "trend", key)
    w = 0.04 * normal(seed, "walk0", key)
    out: dict[str, int] = {}
    for i in range(n_days):
        d = today - timedelta(days=n_days - i)
        ds = d.isoformat()
        w = max(-0.14, min(0.14, 0.8 * w + 0.03 * normal(seed, "walk", key, ds)))
        season = 1.0 + amp * math.sin(2.0 * math.pi * (d.weekday() + phase) / 7.0)
        drift = 1.0 + trend * (i / max(1, n_days - 1) - 0.5)
        if gaps and (today - d).days > 7 and unit(seed, "gap", key, ds) < 0.07:
            continue
        out[ds] = max(49, round(base * (1.0 + w) * season * drift))
    return out


def _target_drop(seed: int, key: str) -> float:
    u = unit(seed, "tier", key)
    acc = 0.0
    for weight, lo, hi in TIER_MIX:
        acc += weight
        if u < acc:
            return lo + (hi - lo) * unit(seed, "drop", key)
    lo, hi = TIER_MIX[3][1], TIER_MIX[3][2]
    return lo + (hi - lo) * unit(seed, "drop", key)


def _trip_dates(today: date, *, seed: int, key: str, window: str) -> tuple[date, date]:
    patterns = STRICT_PATTERNS if window == "strict" else FLEX_PATTERNS
    weekday, nights = patterns[int(unit(seed, "pattern", key, window) * len(patterns))]
    weeks = 2 + int(unit(seed, "weeks", key, window) * 14)
    depart = next_weekday(today + timedelta(weeks=weeks), weekday)
    return depart, depart + timedelta(days=nights)


def build_series_and_fares(
    settings: Settings,
    catalog: Catalog,
    plans: dict[str, RoutePlan],
    *,
    now: datetime,
    seed: int,
) -> list[Fare]:
    """Fill ``plan.series`` for every route and return today's synthetic fares."""
    today = now.date()
    flex_enabled = settings.search.flex.enabled
    min_days = max(1, settings.history.min_baseline_days)
    depart_ok = settings.search.depart_weekday_idx
    return_ok = settings.search.return_weekday_idx
    observed_at = iso_utc(now)
    fares: list[Fare] = []
    for plan in plans.values():
        if plan.prior_days == 0 and not plan.has_fare:
            continue
        origin = catalog.origin(plan.origin)
        city = catalog.city(plan.city)
        nation = catalog.nation(plan.iso2)
        base = base_fare(origin, city, nation, seed=seed)
        if not plan.flex_only:
            plan.series["strict"] = synth_series(base, today, plan.prior_days, seed=seed, key=plan.key, gaps=plan.gaps)
        if flex_enabled and (plan.flex_only or unit(seed, "has-flex", plan.key) < 0.6):
            plan.series["flex"] = synth_series(
                base * 1.03, today, plan.prior_days, seed=seed, key=plan.key + "|flex", gaps=plan.gaps
            )
        if not plan.has_fare:
            continue

        km = route_distance_km(origin, city)
        stops = typical_stops(km, plan.iso2, seed, plan.key)
        minutes = one_way_minutes(km, stops, seed, plan.key)
        airline = pick_carrier(nation.region, seed, plan.key)
        dest_airport = city.airports[int(unit(seed, "arr", plan.key) * len(city.airports))]
        windows = [plan.primary_window]
        if not plan.flex_only and "flex" in plan.series:
            windows.append("flex")
        for window in windows:
            series = plan.series.get(window) or {}
            values = list(series.values())
            if window == plan.primary_window and len(values) >= min_days:
                price = statistics.median(values) * (1.0 - _target_drop(seed, plan.key) / 100.0)
            elif values:
                anchor = statistics.median(values) if len(values) >= min_days else values[-1]
                price = anchor * (1.0 + 0.04 * normal(seed, "today", plan.key, window))
            else:
                price = base * (1.03 if window == "flex" else 1.0) * (1.0 + 0.05 * normal(seed, "new", plan.key))
            depart, ret = _trip_dates(today, seed=seed, key=plan.key, window=window)
            fares.append(
                Fare(
                    origin=plan.origin,
                    city=plan.city,
                    price_usd=max(49, round(price)),
                    depart_date=depart.isoformat(),
                    return_date=ret.isoformat(),
                    nights=(ret - depart).days,
                    window=window,  # type: ignore[arg-type]
                    source="demo",
                    observed_at=observed_at,
                    google_flights_link=google_flights_link(plan.origin, dest_airport, depart.isoformat(), ret.isoformat()),
                    dest_airport=dest_airport,
                    airline=airline,
                    stops=stops,
                    duration_minutes=minutes,  # outbound flight time, like Travelpayouts duration_to
                    found_at=iso_utc(now - timedelta(minutes=20 + int(unit(seed, "found", plan.key, window) * 1800))),
                    aviasales_link=None,
                    weekday_match=depart.weekday() in depart_ok and ret.weekday() in return_ok,
                )
            )
    return fares


# --------------------------------------------------------------------------- history coverage
def plan_coverage(
    settings: Settings, catalog: Catalog, plans: dict[str, RoutePlan], *, day: date, today: date
) -> tuple[dict[str, int], dict[str, dict[str, int]]]:
    """Coverage + per-airport route counts as they were on ``day`` (a past run), from the plan."""
    min_days = max(1, settings.history.min_baseline_days)
    ds = day.isoformat()
    airport = {o: {"routes_tracked": 0, "routes_with_fares": 0, "routes_verified": 0} for o in settings.origins}
    nation_state: dict[str, int] = {}  # 2 = live, 1 = warming, 0 = no data
    with_fares = verified = 0
    for plan in plans.values():
        bucket = airport[plan.origin]
        bucket["routes_tracked"] += 1
        days = sorted(plan.series.get(plan.primary_window, {}))
        first = days[0] if days else (today.isoformat() if plan.has_fare else None)
        active = first is not None and first <= ds and (plan.has_fare or ds < today.isoformat())
        state = 0
        if active:
            with_fares += 1
            bucket["routes_with_fares"] += 1
            state = 1
            if bisect.bisect_left(days, ds) >= min_days:
                verified += 1
                bucket["routes_verified"] += 1
                state = 2
        nation_state[plan.iso2] = max(nation_state.get(plan.iso2, 0), state)
    states = Counter(nation_state.get(n.iso2, 0) for n in catalog.nations)
    coverage = {
        "nations_total": len(catalog.nations),
        "live": states[2],
        "warming_up": states[1],
        "no_data": states[0],
        "gateway_mapped": sum(1 for n in catalog.nations if n.is_gateway or any(c.is_gateway for c in n.cities)),
        "cities_total": len(catalog.cities()),
        "routes_total": len(plans),
        "routes_with_fares": with_fares,
        "routes_verified": verified,
        "routes_warming": with_fares - verified,
    }
    return coverage, airport


# --------------------------------------------------------------------------- telemetry
def prior_run_times(now: datetime, count: int, cadence_hours: int, seed: int) -> list[datetime]:
    """Start times of ``count`` earlier cron runs (oldest first), with GitHub's usual start delays."""
    slot = now.replace(minute=0, second=0, microsecond=0)
    slot -= timedelta(hours=slot.hour % max(1, cadence_hours))
    times = []
    for k in range(count, 0, -1):
        s = slot - timedelta(hours=cadence_hours * k)
        tag = s.isoformat()
        times.append(s + timedelta(minutes=4 + int(unit(seed, "delay", tag) * 18), seconds=int(unit(seed, "delay-s", tag) * 60)))
    return times


def planned_duration_s(settings: Settings, *, seed: int, tag: str) -> int:
    """Deterministic simulated run duration (depends only on seed + tag).

    Lets the final demo run be placed so it *finishes* at `now` instead of in the future.
    """
    gap_cap = settings.travelpayouts.gapfill.max_requests_per_run
    gap_n = int(gap_cap * (0.82 + 0.18 * unit(seed, tag, "gap-n")))
    return int(round(150 + gap_n * 0.2 + 25 * unit(seed, tag, "duration")))


def simulate_requests(rec: Any, settings: Settings, *, started: datetime, seed: int, tag: str, degraded: bool) -> dict[str, Any]:
    """Record one run's worth of plausible provider requests on a ``TelemetryRecorder``.

    Latency: lognormal around a per-run median of 315-395 ms (bulk sweeps ~2.2x slower, SerpApi ~7x),
    giving p50 ~0.3-0.45 s and p95 ~0.9-1.6 s. Errors are rare; the ``degraded`` run gets 429s and 5 % failures.
    """
    origins = settings.origins
    median = 315.0 + 80.0 * unit(seed, tag, "lat-median")
    retries_max = settings.travelpayouts.max_retries + 1

    def latency(kind: str, j: object) -> float:
        scale = {"bulk": 2.2, "serp": 7.0}.get(kind, 1.0)
        return round(max(45.0, median * scale * math.exp(0.6 * normal(seed, tag, kind, j))), 1)

    bulk_requests = 0
    for o in origins:
        for endpoint in settings.travelpayouts.bulk.endpoints:
            pages = 2 if unit(seed, tag, "pages", o, endpoint) < 0.25 else 1
            for page in range(pages):
                rec.record_request(
                    provider="travelpayouts", endpoint=endpoint, origin=o, status_code=200,
                    latency_ms=latency("bulk", f"{o}{endpoint}{page}"), ok=True,
                )  # fmt: skip
                bulk_requests += 1

    gap_cap = settings.travelpayouts.gapfill.max_requests_per_run
    gap_n = int(gap_cap * (0.82 + 0.18 * unit(seed, tag, "gap-n")))
    throttled = {int(unit(seed, tag, "429", i) * gap_n) for i in range(6 + int(unit(seed, tag, "n429") * 5))} if degraded else set()
    err_rate = 0.05 if degraded else 0.003
    for j in range(gap_n):
        o = origins[j % len(origins)]
        if j in throttled:  # 429 then success on retry (Retry-After honoured)
            rec.record_request(
                provider="travelpayouts", endpoint="prices_for_dates", origin=o, status_code=200,
                latency_ms=latency("gap", j), ok=True, attempts=2, http_429=1,
            )  # fmt: skip
        elif unit(seed, tag, "err", j) < err_rate:
            timeout = unit(seed, tag, "timeout", j) < 0.4
            rec.record_request(
                provider="travelpayouts", endpoint="prices_for_dates", origin=o,
                status_code=None if timeout else 502,
                latency_ms=settings.travelpayouts.timeout_seconds * 1000.0 if timeout else latency("gap", j),
                ok=False, attempts=retries_max, error="timeout" if timeout else "HTTP 502",
            )  # fmt: skip
        else:
            rec.record_request(
                provider="travelpayouts", endpoint="prices_for_dates", origin=o, status_code=200,
                latency_ms=latency("gap", j), ok=True,
            )  # fmt: skip

    allowance = max(0, int(rec.serpapi_allowance(started)))
    start_idx = int(rec.serpapi_next_origin_index)
    for k in range(allowance):
        o = origins[(start_idx + k) % len(origins)]
        rec.record_request(
            provider="serpapi", endpoint="google_travel_explore", origin=o, status_code=200,
            latency_ms=latency("serp", k), ok=True,
        )  # fmt: skip
    if allowance:
        rec.consume_serpapi(started, allowance)
        rec.serpapi_next_origin_index = (start_idx + allowance) % len(origins)

    rec.set_provider_status("travelpayouts", "degraded" if degraded else "ok", error="HTTP 429 rate limiting" if degraded else None)
    rec.set_provider_status("serpapi", "ok" if allowance else "quota_exhausted")
    bulk_fares = int(1400 + 500 * unit(seed, tag, "bulk-fares"))
    found = int(gap_n * (0.35 + 0.15 * unit(seed, tag, "found")))
    serp_fares = allowance * (14 + int(unit(seed, tag, "serp-fares") * 10))
    rec.add_stage("bulk", requests=bulk_requests, fares=bulk_fares)
    rec.add_stage(
        "gapfill", requests=gap_n, routes_checked=gap_n, routes_found=found,
        routes_pending=int(300 + 500 * unit(seed, tag, "pending")), budget_exhausted=False,
    )  # fmt: skip
    rec.add_stage("serpapi", requests=allowance, fares=serp_fares)
    add_origin_fares = getattr(rec, "add_origin_fares", None)  # Agent 1 extension (by_origin.fares_found)
    total_fares = bulk_fares + 2 * found + serp_fares
    if callable(add_origin_fares):
        for i, o in enumerate(origins):
            add_origin_fares(o, total_fares // len(origins) + (1 if i < total_fares % len(origins) else 0))
    return {
        "duration_s": planned_duration_s(settings, seed=seed, tag=tag),
        "fares": total_fares,
        "routes_updated": int(900 + 400 * unit(seed, tag, "updated")),
        "serp_requests": allowance,
    }


def synth_history(
    settings: Settings,
    catalog: Catalog,
    plans: dict[str, RoutePlan],
    *,
    now: datetime,
    runs: int,
    seed: int,
) -> tuple[dict[str, Any] | None, datetime | None]:
    """Drive ``runs`` earlier TelemetryRecorder runs (oldest first). Returns (TelemetryDoc, last start)."""
    if runs <= 0:
        return None, None
    from ..telemetry import TelemetryRecorder

    times = prior_run_times(now, runs, settings.schedule.cadence_hours, seed)
    degraded_at = runs // 3  # exactly one DEGRADED run, about two thirds of the way back
    doc: dict[str, Any] | None = None
    for i, started in enumerate(times):
        rec = TelemetryRecorder(settings, previous=doc, started_at=started, mode="demo")
        sim = simulate_requests(rec, settings, started=started, seed=seed, tag=f"run-{i}", degraded=i == degraded_at)
        coverage, airport_routes = plan_coverage(settings, catalog, plans, day=started.date(), today=now.date())
        maturity = round(100.0 * coverage["routes_verified"] / coverage["routes_with_fares"], 1) if coverage["routes_with_fares"] else 0.0
        doc = rec.finalize(
            finished_at=started + timedelta(seconds=sim["duration_s"]),
            fares_found=sim["fares"],
            routes_updated=sim["routes_updated"],
            deals_found=int(18 + 14 * unit(seed, f"run-{i}", "deals")),
            alerts_sent=1 if unit(seed, f"run-{i}", "alerts") < 0.12 else 0,
            coverage=coverage,
            baseline_maturity_pct=maturity,
            airport_routes=airport_routes,
        )
    return doc, times[-1]


# --------------------------------------------------------------------------- entry point
def seed_demo(
    settings: Settings,
    catalog: Catalog,
    *,
    now: datetime,
    data_dir: Path,
    web_out: Path,
    days: int = 45,
    runs: int = 30,
    seed: int = DEFAULT_DEMO_SEED,
) -> dict[str, Any]:
    """Generate demo state in ``data_dir`` and ``mode: "demo"`` bundles in ``web_out`` (no network)."""
    from ..engine import process_run
    from ..export import export_bundles
    from ..history.baselines import BaselineStore, save_baselines
    from ..history.statefile import check_data_dir
    from ..telemetry import TelemetryRecorder, save_telemetry

    now = ensure_utc(now).replace(microsecond=0)
    data_dir = Path(data_dir)
    web_out = Path(web_out)
    _guard(data_dir)
    check_data_dir(data_dir, "demo")
    if days < 1 or runs < 1:
        raise ValueError("days and runs must be >= 1")
    days = min(days, settings.history.window_days)
    removed = _wipe_state(data_dir)
    log.info("seed-demo: seed=%d now=%s days=%d runs=%d -> %s (wiped %d old files)", seed, iso_utc(now), days, runs, data_dir, len(removed))
    paths = state_paths(data_dir)

    # 1. Prior-day series -> history/route_baselines.json (Agent 2's exact schema).
    plans = plan_routes(settings, catalog, seed=seed, days=days)
    fares = build_series_and_fares(settings, catalog, plans, now=now, seed=seed)
    store = BaselineStore(settings.history.window_days)
    for plan in plans.values():
        for window, series in plan.series.items():
            if series:
                store.set_series(plan.key, window, series)

    # 2. Earlier runs -> telemetry.json (Agent 1's exact TelemetryDoc shape).
    history_doc, last_prior = synth_history(settings, catalog, plans, now=now, runs=runs - 1, seed=seed)
    save_baselines(paths.baselines, store, mode="demo", now=last_prior or now - timedelta(hours=settings.schedule.cadence_hours))
    if history_doc is not None:
        save_telemetry(paths.telemetry, history_doc)

    # 3. Today's fares through the REAL engine (no alerts).
    # The final run *finishes* at `now` (a run that ended in the future would read "last OK in 2m").
    started = now - timedelta(seconds=planned_duration_s(settings, seed=seed, tag="today"))
    rec = TelemetryRecorder(settings, previous=history_doc, started_at=started, mode="demo")
    sim = simulate_requests(rec, settings, started=started, seed=seed, tag="today", degraded=False)
    checked = {p.key: ("found" if p.has_fare else "empty") for p in plans.values() if p.has_fare or p.prior_days}
    ingest = IngestResult(
        fares=sorted(fares, key=lambda f: (f.key, f.window, f.depart_date)),
        route_checks=checked,
        provider_status={"travelpayouts": "ok", "serpapi": "ok" if sim["serp_requests"] else "quota_exhausted"},
        stats={"rows_received": len(fares) * 3, "rows_kept": len(fares), "rejected_duration": len(fares)},
    )
    result = process_run(
        settings,
        Secrets(),
        catalog,
        ingest,
        data_dir=data_dir,
        now=now,
        telemetry=rec,
        send_alerts=False,
        persist=True,
        mode="demo",
    )

    # 4. Finalize telemetry, then export the demo bundles.
    doc = rec.finalize(
        finished_at=started + timedelta(seconds=sim["duration_s"]),  # == now
        fares_found=len(fares),
        routes_updated=result.routes_updated,
        deals_found=len(result.deals),
        alerts_sent=0,
        coverage=result.coverage,
        baseline_maturity_pct=result.baseline_maturity_pct,
        airport_routes=result.airport_routes,
    )
    save_telemetry(paths.telemetry, doc)
    export = export_bundles(settings, catalog, result, doc, out_dir=web_out, mode="demo", now=now)

    tiers = Counter(r.tier for r in result.routes.values() if r.status == "VERIFIED")
    summary = {
        "mode": "demo",
        "seed": seed,
        "now": iso_utc(now),
        "days": days,
        "runs": runs,
        "data_dir": str(data_dir),
        "web_out": str(web_out),
        "fares": len(fares),
        "coverage": dict(result.coverage),
        "baseline_maturity_pct": result.baseline_maturity_pct,
        "tiers": {t: tiers.get(t, 0) for t in ("STEAL", "GREAT_DEAL", "GOOD_DEAL", "TYPICAL", "ABOVE_AVG", "OVERPRICED")},
        "telemetry_runs": len(doc.get("runs") or []),
        "health": (doc.get("health") or {}).get("status"),
        "export": dict(export),
    }
    log.info("seed-demo: %s", summary)
    return summary
