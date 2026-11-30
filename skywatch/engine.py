"""Scoring engine for one run (ARCHITECTURE.md §2, §7, §8, §13).

``process_run`` merges fresh fares into the current-fare snapshots, records the daily-lowest
observations, scores **every** catalog route (VERIFIED / WARMING_UP / NO_DATA) against its own
prior-day history, selects alert candidates, dispatches new (non-duplicate) deals through a
``Notifier`` and persists git-safe JSON state. Every route is treated identically: there are no
regional weights or per-country special cases anywhere in the engine.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from .alerts.ledger import entries_for_deals, load_ledger, save_ledger
from .alerts.select import filter_new_deals, select_candidates
from .catalog import Catalog
from .colors import score_color
from .config import Secrets, Settings
from .geo import haversine_km
from .history.baselines import BaselineStore, load_baselines, save_baselines
from .history.snapshots import SnapshotMerge, best_fresh_fares, load_snapshots, merge_snapshots, save_snapshots
from .history.statefile import check_data_dir
from .models import BundleMode, DealTier, Fare, IngestResult, NationCoverage, RouteStatus, TripWindow, route_key
from .paths import state_paths
from .scoring import (
    ProvisionalInput,
    classify_tier,
    compute_drop_pct,
    deal_score,
    provisional_value_scores,
    round_half_up,
)
from .timeutil import ensure_utc, today_utc

if TYPE_CHECKING:  # Agent 1's module; never imported at runtime here.
    from .telemetry import TelemetryRecorder

log = logging.getLogger(__name__)

#: Alert channels reported in ``EngineResult.alert_channels``.
CHANNELS: tuple[str, ...] = ("telegram", "email")
#: Valid channel statuses (§8).
CHANNEL_STATUSES: frozenset[str] = frozenset({"sent", "skipped", "not_configured", "error", "disabled"})
#: City / globe-point status precedence: VERIFIED > WARMING_UP > NO_DATA.
STATUS_RANK: dict[str, int] = {"VERIFIED": 2, "WARMING_UP": 1, "NO_DATA": 0}


@dataclass
class ScoredRoute:
    """One catalog route after scoring (§13). Scores are non-null only when ``status == "VERIFIED"``."""

    key: str
    origin: str
    city: str
    iso2: str
    status: RouteStatus
    fare: Fare | None  # primary current fare: strict, else flex
    fresh: bool  # the primary fare was fetched in this run (not carried forward)
    baseline: dict[str, Any] | None  # prior-day BaselineStats of `window`
    sample_days: int  # prior distinct days in the `window` series
    drop_pct: float | None
    deal_score: float | None
    tier: DealTier | None
    color: str | None
    provisional_value_score: float | None
    provisional_color: str | None
    series: dict[str, int]  # daily-lowest series of `window` (today included when observed)

    @property
    def window(self) -> TripWindow:
        """Window of the primary fare; ``"strict"`` when the route has no fare."""
        return self.fare.window if self.fare is not None else "strict"

    @property
    def has_fare(self) -> bool:
        return self.fare is not None

    @property
    def price_usd(self) -> int | None:
        return self.fare.price_usd if self.fare is not None else None


@dataclass
class EngineResult:
    """Everything the exporter, telemetry and CLI need from one engine run (§13)."""

    routes: dict[str, ScoredRoute]  # EVERY catalog route incl. NO_DATA, catalog order
    deals: list[ScoredRoute]  # alert candidates this run (pre-dedup), drop desc
    alerts_sent: int  # deals delivered through >= 1 channel this run
    alert_channels: dict[str, str]  # telegram/email -> sent|skipped|not_configured|error|disabled
    coverage: dict[str, int]  # Coverage (§9.3)
    baseline_maturity_pct: float
    routes_updated: int  # routes with at least one fresh fare this run
    airport_routes: dict[str, dict[str, int]]  # origin -> {routes_tracked, routes_with_fares, routes_verified}
    run_day: str | None = None  # observation day (UTC) used for scoring; the exporter's sparkline end


class Notifier(Protocol):
    """Alert delivery. Must never raise; returns ``{channel: status}``."""

    def dispatch(self, deals: list[ScoredRoute], context: dict[str, Any]) -> dict[str, str]: ...


# --------------------------------------------------------------------------- helpers
def enabled_windows(settings: Settings) -> tuple[TripWindow, ...]:
    return ("strict", "flex") if settings.search.flex.enabled else ("strict",)


def catalog_route_keys(settings: Settings, catalog: Catalog) -> list[str]:
    """Every monitored route key: city-major (catalog order), origins in ``settings.origins`` order."""
    return [route_key(o, c.code) for c in catalog.cities() for o in settings.origins]


def _route_distances(settings: Settings, catalog: Catalog) -> dict[str, float]:
    out: dict[str, float] = {}
    for city in catalog.cities():
        for code in settings.origins:
            o = catalog.origin(code)
            out[route_key(code, city.code)] = haversine_km(o.lat, o.lon, city.lat, city.lon)
    return out


def score_routes(
    settings: Settings,
    catalog: Catalog,
    merge: SnapshotMerge,
    baselines: BaselineStore,
    *,
    today: str,
) -> dict[str, ScoredRoute]:
    """Score every catalog route identically against its own prior-day history (§7.3-7.5)."""
    min_days = max(1, int(settings.history.min_baseline_days))
    clamp = settings.scoring.clamp_pct
    distances = _route_distances(settings, catalog)
    routes: dict[str, ScoredRoute] = {}
    provisional_inputs: list[ProvisionalInput] = []
    for city in catalog.cities():
        for origin in settings.origins:
            key = route_key(origin, city.code)
            fare = merge.primary(key)
            window: TripWindow = fare.window if fare is not None else "strict"
            stats = baselines.stats(key, window, today)
            sample_days = stats["sample_days"] if stats else 0
            route = ScoredRoute(
                key=key,
                origin=origin,
                city=city.code,
                iso2=city.iso2,
                status="NO_DATA",
                fare=fare,
                fresh=fare is not None and merge.is_fresh(key, window),
                baseline=stats,
                sample_days=sample_days,
                drop_pct=None,
                deal_score=None,
                tier=None,
                color=None,
                provisional_value_score=None,
                provisional_color=None,
                series=baselines.series(key, window),
            )
            if fare is not None:
                if stats is not None and sample_days >= min_days:
                    route.status = "VERIFIED"
                    route.drop_pct = compute_drop_pct(stats["median"], fare.price_usd)
                    route.deal_score = deal_score(route.drop_pct, clamp)
                    route.tier = classify_tier(route.drop_pct)
                    route.color = score_color(route.deal_score)
                else:
                    route.status = "WARMING_UP"
                provisional_inputs.append(
                    ProvisionalInput(key, city.code, fare.window, fare.price_usd, distances[key])
                )
            routes[key] = route
    for key, (score, color) in provisional_value_scores(provisional_inputs, clamp).items():
        routes[key].provisional_value_score = score
        routes[key].provisional_color = color
    return routes


# --------------------------------------------------------------------------- §7.6 aggregations
def pick_city_best(routes: Sequence[ScoredRoute]) -> ScoredRoute | None:
    """§7.6: the VERIFIED route with the max deal_score, else the cheapest route with a fare.

    ``routes`` must be in canonical origin order; ties keep that order.
    """
    return pick_best_deal(routes) or pick_cheapest(routes)


def pick_cheapest(routes: Iterable[ScoredRoute]) -> ScoredRoute | None:
    """Route with the lowest primary-fare price; ties keep the first (canonical) one."""
    best: ScoredRoute | None = None
    for r in routes:
        if r.fare is not None and (best is None or r.fare.price_usd < best.fare.price_usd):  # type: ignore[union-attr]
            best = r
    return best


def pick_best_deal(routes: Iterable[ScoredRoute]) -> ScoredRoute | None:
    """VERIFIED route with the highest deal_score; ties keep the first (canonical) one."""
    best: ScoredRoute | None = None
    for r in routes:
        if r.status == "VERIFIED" and r.deal_score is not None:
            if best is None or r.deal_score > (best.deal_score or 0.0):
                best = r
    return best


def best_status(routes: Iterable[ScoredRoute]) -> RouteStatus:
    """Best status among routes: VERIFIED > WARMING_UP > NO_DATA."""
    status: RouteStatus = "NO_DATA"
    for r in routes:
        if STATUS_RANK[r.status] > STATUS_RANK[status]:
            status = r.status
    return status


def nation_coverage(routes: Iterable[ScoredRoute]) -> NationCoverage:
    """LIVE if any route is VERIFIED, WARMING_UP if any has a fare, else NO_DATA."""
    status = best_status(routes)
    return "LIVE" if status == "VERIFIED" else ("WARMING_UP" if status == "WARMING_UP" else "NO_DATA")


def is_gateway_nation(nation: Any) -> bool:
    """Airport-less microstate served through a gateway city (MC AD LI SM)."""
    return bool(nation.is_gateway or any(c.is_gateway for c in nation.cities))


def compute_coverage(settings: Settings, catalog: Catalog, routes: dict[str, ScoredRoute]) -> dict[str, int]:
    """Coverage counters (§9.3)."""
    counts = {"LIVE": 0, "WARMING_UP": 0, "NO_DATA": 0}
    for nation in catalog.nations:
        nation_routes = [routes[route_key(o, c.code)] for c in nation.cities for o in settings.origins]
        counts[nation_coverage(nation_routes)] += 1
    all_routes = list(routes.values())
    return {
        "nations_total": len(catalog.nations),
        "live": counts["LIVE"],
        "warming_up": counts["WARMING_UP"],
        "no_data": counts["NO_DATA"],
        "gateway_mapped": sum(1 for n in catalog.nations if is_gateway_nation(n)),
        "cities_total": len(catalog.cities()),
        "routes_total": len(all_routes),
        "routes_with_fares": sum(1 for r in all_routes if r.fare is not None),
        "routes_verified": sum(1 for r in all_routes if r.status == "VERIFIED"),
        "routes_warming": sum(1 for r in all_routes if r.status == "WARMING_UP"),
    }


def baseline_maturity_pct(coverage: dict[str, int]) -> float:
    """``round(100 * routes_verified / routes_with_fares, 1)``, or 0.0 when no route has a fare."""
    with_fares = coverage.get("routes_with_fares", 0)
    if not with_fares:
        return 0.0
    return round_half_up(100 * coverage.get("routes_verified", 0) / with_fares, 1)


def compute_airport_routes(settings: Settings, routes: dict[str, ScoredRoute]) -> dict[str, dict[str, int]]:
    """Per origin: routes tracked / with fares / verified (feeds telemetry AirportHealth)."""
    out = {o: {"routes_tracked": 0, "routes_with_fares": 0, "routes_verified": 0} for o in settings.origins}
    for r in routes.values():
        bucket = out.setdefault(r.origin, {"routes_tracked": 0, "routes_with_fares": 0, "routes_verified": 0})
        bucket["routes_tracked"] += 1
        if r.fare is not None:
            bucket["routes_with_fares"] += 1
        if r.status == "VERIFIED":
            bucket["routes_verified"] += 1
    return out


# --------------------------------------------------------------------------- alert dispatch
def idle_channel_statuses(secrets: Secrets) -> dict[str, str]:
    """Statuses when nothing is dispatched: ``not_configured`` without secrets, else ``skipped``."""
    return {
        "telegram": "skipped" if secrets.has_telegram else "not_configured",
        "email": "skipped" if secrets.has_email else "not_configured",
    }


def _normalize_statuses(raw: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(raw, dict):
        for channel, status in raw.items():
            if status not in CHANNEL_STATUSES:
                log.warning("alerts: channel %s returned unknown status %r; treating as error", channel, status)
                status = "error"
            out[str(channel)] = status
    for channel in CHANNELS:
        out.setdefault(channel, "skipped")
    return out


def _interim_health(telemetry: TelemetryRecorder | None) -> dict[str, Any] | None:
    if telemetry is None:
        return None
    try:
        snapshot = telemetry.interim()
    except Exception:  # telemetry must never break alerting
        log.exception("telemetry.interim() failed; alert footer will omit run health")
        return None
    return snapshot if isinstance(snapshot, dict) else None


# --------------------------------------------------------------------------- the run
def process_run(
    settings: Settings,
    secrets: Secrets,
    catalog: Catalog,
    ingest: IngestResult,
    *,
    data_dir: Path,
    now: datetime,
    telemetry: TelemetryRecorder | None,
    send_alerts: bool,
    persist: bool,
    mode: BundleMode = "live",
    notifier: Notifier | None = None,
) -> EngineResult:
    """Run the historical engine for one pipeline run (§2, §13).

    * State lives under ``skywatch.paths.state_paths(data_dir)``. It is always *read* (mode-guarded)
      so dry runs score realistically, and only *written* when ``persist`` is True.
    * Observation day = ``skywatch.timeutil.today_utc(now)``.
    * Alerts are dispatched only when ``send_alerts`` is True and ``settings.alerts.enabled``; the
      ledger records deals only after at least one channel reported ``sent`` and only when persisting.

    Raises ``StateModeError`` on a mode mismatch (live run vs non-live state, or a non-live run
    pointed at the live ``data/`` dir).
    """
    now = ensure_utc(now)
    today = today_utc(now)
    data_dir = Path(data_dir)
    check_data_dir(data_dir, mode)
    paths = state_paths(data_dir)
    windows = enabled_windows(settings)

    baselines = load_baselines(paths.baselines, mode=mode, window_days=settings.history.window_days)
    stored = load_snapshots(paths.snapshots, mode=mode)
    ledger = load_ledger(paths.alerts_ledger, mode=mode)

    # 1. Snapshots: fresh replaces per window; carried-forward fares expire by TTL / departure.
    valid_keys = frozenset(catalog_route_keys(settings, catalog))
    unknown = sum(1 for f in ingest.fares if f.key not in valid_keys)
    if unknown:
        log.warning("engine: ignored %d fares for routes outside the catalog", unknown)
    fresh = best_fresh_fares(ingest.fares, valid_keys=valid_keys, windows=windows)
    merge = merge_snapshots(stored, fresh, now=now, ttl_hours=settings.snapshots.ttl_hours, windows=windows)

    # 2. Baselines: only fresh fares add (daily-lowest) observations.
    for (key, window), fare in sorted(fresh.items()):
        baselines.observe(key, window, today, fare.price_usd)
    baselines.trim(today)

    # 3. Score every route, then aggregate.
    routes = score_routes(settings, catalog, merge, baselines, today=today)
    coverage = compute_coverage(settings, catalog, routes)
    maturity = baseline_maturity_pct(coverage)
    airport_routes = compute_airport_routes(settings, routes)

    # 4. Alerts: candidates (pre-dedup) -> new deals (ledger cooldown) -> notifier.
    deals = select_candidates(routes.values(), settings)
    new_deals = filter_new_deals(deals, ledger, settings.alerts, now=now)
    if not settings.alerts.enabled or not send_alerts:
        channels = {c: "disabled" for c in CHANNELS}
    elif not new_deals:
        channels = idle_channel_statuses(secrets)
    else:
        if not persist:
            log.warning("alerts: sending without persistence; the dedup ledger will not record them")
        if notifier is None:
            from .alerts import build_notifier

            notifier = build_notifier(settings, secrets, catalog)
        context = {
            "now": now,
            "run_day": today,
            "mode": mode,
            "dashboard_url": settings.dashboard_url,
            "health": _interim_health(telemetry),
            "coverage": dict(coverage),
            "baseline_maturity_pct": maturity,
            "candidates_total": len(deals),
        }
        try:
            raw = notifier.dispatch(list(new_deals), context)
        except Exception:  # a notifier must never take the pipeline down
            log.exception("alerts: notifier raised; marking channels as error")
            raw = {c: "error" for c in CHANNELS}
        channels = _normalize_statuses(raw)
    sent_via = [c for c, s in sorted(channels.items()) if s == "sent"]
    alerts_sent = len(new_deals) if sent_via else 0
    log.info(
        "engine: %d routes, %d with fares, %d verified, %d candidates, %d new, alerts=%s",
        coverage["routes_total"],
        coverage["routes_with_fares"],
        coverage["routes_verified"],
        len(deals),
        len(new_deals),
        channels,
    )

    # 5. Persist deterministic JSON state (never on dry runs).
    if persist:
        save_baselines(paths.baselines, baselines, mode=mode, now=now)
        save_snapshots(paths.snapshots, merge.current, mode=mode, now=now)
        if alerts_sent:
            ledger.record(entries_for_deals(new_deals, now=now, channels=sent_via))
            ledger.prune(now, settings.alerts.ledger_retention_days)
            save_ledger(paths.alerts_ledger, ledger, mode=mode, now=now)

    return EngineResult(
        routes=routes,
        deals=deals,
        alerts_sent=alerts_sent,
        alert_channels=channels,
        coverage=coverage,
        baseline_maturity_pct=maturity,
        routes_updated=len({key for key, _ in fresh}),
        airport_routes=airport_routes,
        run_day=today,
    )
