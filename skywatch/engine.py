"""The engine of one run (ARCHITECTURE.md §7, §8).

``process_run`` derives every trip of the universe from the stored offers, adds the sample of every fresh current
fare to its history, scores each trip against its own prior days, selects the alert candidates, dispatches the
new deals through a ``Notifier`` and saves the baselines and the alert ledger. Nothing about a trip is carried
from run to run except the offers, the baseline series and the ledger. Every trip is treated identically: there
are no regional weights or per-country cases anywhere in the engine.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, get_args

from .alerts.ledger import entries_for_deals, load_ledger, save_ledger
from .alerts.select import filter_new_deals, select_candidates
from .catalog import Catalog, Nation
from .colors import score_color
from .config import Secrets, Settings
from .history.baselines import BaselineStore, load_baselines, save_baselines
from .history.offers import OfferStore, TripRecord, current_offers, is_usable, load_offers
from .history.statefile import check_data_dir
from .links import google_flights_link
from .models import (
    FARE_SOURCE_BY_MODE,
    TRIP_TYPES,
    BundleMode,
    ChannelStatus,
    DealTier,
    Fare,
    IngestResult,
    NationCoverage,
    NoDataReason,
    Offer,
    TripStatus,
    TripType,
)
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
from .trips import Trip, TripContext, slot_label, trip_universe
from .words import plural

if TYPE_CHECKING:
    from .telemetry import TelemetryRecorder

log = logging.getLogger(__name__)

#: Alert channels reported in ``EngineResult.alert_channels``.
CHANNELS: tuple[str, ...] = ("telegram", "email")
#: City status precedence: VERIFIED > WARMING_UP > NO_DATA.
STATUS_RANK: dict[str, int] = {"VERIFIED": 2, "WARMING_UP": 1, "NO_DATA": 0}

_KNOWN_STATUSES: frozenset[str] = frozenset(get_args(ChannelStatus))


@dataclass(frozen=True, slots=True)
class DerivedTrip:
    """The current fare of one trip and what comes with it (§7.2), and its no-data reason (§7.3)."""

    fare: Fare | None
    fresh: bool  # this run confirmed the fare
    alternatives: tuple[Offer, ...]  # the other offers of the same answer, each with another departure day
    checked_at: str | None  # the last answer
    no_data_reason: NoDataReason | None  # None when there is a fare


@dataclass
class ScoredTrip:
    """One trip after scoring. Scores are set only when ``status == "VERIFIED"``."""

    key: str
    city: str
    iso2: str
    slot: str
    trip: TripType
    break_id: str | None
    label: str  # slot_label
    status: TripStatus
    no_data_reason: NoDataReason | None
    fare: Fare | None
    fresh: bool
    alternatives: list[Offer]
    checked_at: str | None
    baseline: dict[str, Any] | None  # prior-day BaselineStats
    sample_days: int
    drop_pct: float | None
    deal_score: float | None
    tier: DealTier | None
    color: str | None
    provisional_value_score: float | None
    provisional_color: str | None
    series: dict[str, int]  # the trip's series after this run's sample
    distance_km: float
    max_travel_minutes: int | None
    self_transfer: bool

    @property
    def has_fare(self) -> bool:
        return self.fare is not None

    @property
    def price_usd(self) -> int | None:
        return None if self.fare is None else self.fare.price_usd


@dataclass
class EngineResult:
    """Everything the exporter, the telemetry and the CLI need from one engine run."""

    trips: dict[str, ScoredTrip]  # every trip of the universe, catalog order (§7.6)
    deals: list[ScoredTrip]  # alert candidates, sorted (§8)
    new_deals: list[ScoredTrip]  # candidates that passed the cooldown ledger
    alerts_sent: int
    alert_channels: dict[str, ChannelStatus]  # telegram, email
    coverage: dict[str, int]  # Coverage (§7.6)
    baseline_maturity_pct: float
    run_day: str  # YYYY-MM-DD; the sparkline end of the exporter
    ctx: TripContext  # the exporter's calendar block uses it


class Notifier(Protocol):
    """Alert delivery. Must never raise; returns ``{channel: status}``."""

    def dispatch(self, deals: list[ScoredTrip], context: dict[str, Any]) -> dict[str, ChannelStatus]: ...


# ---- §7.2 and §7.3: one trip -------------------------------------------------------------------------


def _no_data_reason(record: TripRecord | None, usable: bool) -> NoDataReason:
    """The first row of the table of §7.3 that applies to a trip without a fare."""
    if record is None:
        return "not_checked"
    if usable and not record.offers:
        return "no_itinerary"
    return "lookup_failed" if record.failed else "stale"


def derive_trip(
    trip: Trip,
    store: OfferStore,
    settings: Settings,
    ctx: TripContext,
    *,
    now: datetime,
    checked: Collection[str],
    mode: BundleMode,
) -> DerivedTrip:
    """The current fare of one trip with its alternatives, or its no-data reason (§7.2, §7.3).

    ``checked`` holds the keys of the trips that got their answer in this run.
    """
    ttl_hours = settings.state.fare_ttl_hours
    record = store.record(trip)
    checked_at = None if record is None else record.checked_at
    offers = current_offers(record, ctx=ctx, now=now, ttl_hours=ttl_hours)
    if not offers or checked_at is None:
        reason = _no_data_reason(record, is_usable(record, now=now, ttl_hours=ttl_hours))
        return DerivedTrip(fare=None, fresh=False, alternatives=(), checked_at=checked_at, no_data_reason=reason)
    best = offers[0]
    fare = Fare(
        city=trip.city,
        trip=trip.trip_type,
        slot=trip.slot.id,
        break_id=trip.slot.break_id,
        offer=best,
        source=FARE_SOURCE_BY_MODE[mode],
        observed_at=checked_at,
        google_flights_link=google_flights_link(
            settings.origins,
            trip.airports,
            best.depart_date,
            best.inbound.departs[:10],  # Google Flights asks for the day the flight home takes off
            market=settings.search.market,
            currency=settings.search.currency,
        ),
    )
    return DerivedTrip(
        fare=fare,
        fresh=trip.key in checked,
        alternatives=offers[1:],
        checked_at=checked_at,
        no_data_reason=None,
    )


def _score(
    trip: Trip, derived: DerivedTrip, baselines: BaselineStore, settings: Settings, ctx: TripContext, run_day: str
) -> ScoredTrip:
    """Status, baseline and scores of one trip (§7.3, §7.4); the provisional score comes later (§7.5)."""
    stats = baselines.stats(trip, run_day)
    sample_days = 0 if stats is None else int(stats["sample_days"])
    fare = derived.fare
    status: TripStatus = "NO_DATA"
    if fare is not None:
        verified = stats is not None and sample_days >= settings.history.min_baseline_days
        status = "VERIFIED" if verified else "WARMING_UP"
    scored = ScoredTrip(
        key=trip.key,
        city=trip.city,
        iso2=trip.iso2,
        slot=trip.slot.id,
        trip=trip.trip_type,
        break_id=trip.slot.break_id,
        label=slot_label(trip.slot, ctx),
        status=status,
        no_data_reason=derived.no_data_reason,
        fare=fare,
        fresh=derived.fresh,
        alternatives=list(derived.alternatives),
        checked_at=derived.checked_at,
        baseline=stats,
        sample_days=sample_days,
        drop_pct=None,
        deal_score=None,
        tier=None,
        color=None,
        provisional_value_score=None,
        provisional_color=None,
        series=baselines.series(trip),
        distance_km=trip.distance_km,
        max_travel_minutes=trip.max_travel_minutes,
        self_transfer=trip.self_transfer,
    )
    if status == "VERIFIED" and fare is not None and stats is not None:
        scored.drop_pct = compute_drop_pct(stats["median"], fare.price_usd)
        scored.deal_score = deal_score(scored.drop_pct, settings.scoring.clamp_pct)
        scored.tier = classify_tier(scored.drop_pct)
        scored.color = score_color(scored.deal_score)
    return scored


# ---- §7.6 aggregations ----------------------------------------------------------------------------------


def pick_city_best(trips: Sequence[ScoredTrip]) -> ScoredTrip | None:
    """The VERIFIED trip with the max deal_score, else the cheapest trip with a fare; ties keep the first."""
    return pick_best_deal(trips) or pick_cheapest(trips)


def pick_cheapest(trips: Iterable[ScoredTrip]) -> ScoredTrip | None:
    """The trip with the lowest price among the trips with a fare; ties keep the first."""
    best: ScoredTrip | None = None
    best_price = 0
    for trip in trips:
        price = trip.price_usd
        if price is not None and (best is None or price < best_price):
            best, best_price = trip, price
    return best


def pick_best_deal(trips: Iterable[ScoredTrip]) -> ScoredTrip | None:
    """The VERIFIED trip with the max deal_score; ties keep the first."""
    best: ScoredTrip | None = None
    best_score = 0.0
    for trip in trips:
        score = trip.deal_score
        if trip.status == "VERIFIED" and score is not None and (best is None or score > best_score):
            best, best_score = trip, score
    return best


def pick_by_trip(trips: Iterable[ScoredTrip]) -> dict[TripType, ScoredTrip | None]:
    """For every trip type, in TRIP_TYPES order, the cheapest trip of that type, or None."""
    items = list(trips)
    return {trip_type: pick_cheapest(t for t in items if t.trip == trip_type) for trip_type in TRIP_TYPES}


def best_status(trips: Iterable[ScoredTrip]) -> TripStatus:
    """The best status among the trips: VERIFIED > WARMING_UP > NO_DATA; NO_DATA for no trips."""
    status: TripStatus = "NO_DATA"
    for trip in trips:
        if STATUS_RANK[trip.status] > STATUS_RANK[status]:
            status = trip.status
    return status


def nation_coverage(trips: Iterable[ScoredTrip]) -> NationCoverage:
    """LIVE with a VERIFIED trip, WARMING_UP with a trip that has a fare, else NO_DATA (also for no trips)."""
    status = best_status(trips)
    if status == "VERIFIED":
        return "LIVE"
    return "WARMING_UP" if status == "WARMING_UP" else "NO_DATA"


def is_gateway_nation(nation: Nation) -> bool:
    """A nation without an airport of its own, watched through a gateway city."""
    return nation.is_gateway or any(city.is_gateway for city in nation.cities)


def compute_coverage(catalog: Catalog, trips: Mapping[str, ScoredTrip]) -> dict[str, int]:
    """The ten Coverage counters (§7.6); ``trips`` is the whole universe."""
    by_nation: dict[str, list[ScoredTrip]] = {}
    for trip in trips.values():
        by_nation.setdefault(trip.iso2, []).append(trip)
    nations: dict[NationCoverage, int] = {"LIVE": 0, "WARMING_UP": 0, "NO_DATA": 0}
    for nation in catalog.nations:
        nations[nation_coverage(by_nation.get(nation.iso2, []))] += 1
    every = list(trips.values())
    return {
        "nations_total": len(catalog.nations),
        "live": nations["LIVE"],
        "warming_up": nations["WARMING_UP"],
        "no_data": nations["NO_DATA"],
        "gateway_mapped": sum(1 for nation in catalog.nations if is_gateway_nation(nation)),
        "cities_total": len(catalog.cities()),
        "trips_total": len(every),
        "trips_with_fares": sum(1 for trip in every if trip.fare is not None),
        "trips_verified": sum(1 for trip in every if trip.status == "VERIFIED"),
        "trips_warming": sum(1 for trip in every if trip.status == "WARMING_UP"),
    }


def baseline_maturity_pct(coverage: Mapping[str, int]) -> float:
    """``round(100 * trips_verified / trips_with_fares, 1)`` half-up, or 0.0 when no trip has a fare."""
    with_fares = coverage.get("trips_with_fares", 0)
    if not with_fares:
        return 0.0
    return round_half_up(Decimal(100 * coverage.get("trips_verified", 0)) / Decimal(with_fares), 1)


# ---- §8 dispatch ----------------------------------------------------------------------------------------


def idle_channel_statuses(secrets: Secrets) -> dict[str, ChannelStatus]:
    """The statuses when there is nothing to send: ``not_configured`` without secrets, else ``skipped``."""
    return {
        "telegram": "skipped" if secrets.has_telegram else "not_configured",
        "email": "skipped" if secrets.has_email else "not_configured",
    }


def _channel_statuses(raw: Any) -> dict[str, ChannelStatus]:
    """One status per channel of CHANNELS: an unknown status counts as ``error``, a missing one as ``skipped``."""
    reported = raw if isinstance(raw, Mapping) else {}
    statuses: dict[str, ChannelStatus] = {}
    for channel in CHANNELS:
        status = reported.get(channel, "skipped")
        if status not in _KNOWN_STATUSES:
            log.warning("alerts: channel %s returned unknown status %r; treating it as error", channel, status)
            status = "error"
        statuses[channel] = status
    return statuses


def _interim_health(telemetry: TelemetryRecorder | None) -> dict[str, Any] | None:
    if telemetry is None:
        return None
    try:
        snapshot = telemetry.interim()
    except Exception:  # telemetry must never break alerting
        log.exception("telemetry.interim() failed; the alert footer leaves out the run health")
        return None
    return snapshot if isinstance(snapshot, dict) else None


def _dispatch(
    new_deals: list[ScoredTrip],
    notifier: Notifier | None,
    context: dict[str, Any],
    *,
    settings: Settings,
    secrets: Secrets,
    catalog: Catalog,
    send_alerts: bool,
) -> dict[str, ChannelStatus]:
    """The channel statuses of §8: disabled, idle, or what the notifier reports (``error`` when it raises)."""
    if not settings.alerts.enabled or not send_alerts:
        return {channel: "disabled" for channel in CHANNELS}
    if not new_deals:
        return idle_channel_statuses(secrets)
    if notifier is None:
        from .alerts import build_notifier

        notifier = build_notifier(settings, secrets, catalog)
    try:
        raw: Any = notifier.dispatch(list(new_deals), context)
    except Exception:  # a notifier must never take the run down
        log.exception("alerts: the notifier raised; every channel is error")
        raw = {channel: "error" for channel in CHANNELS}
    return _channel_statuses(raw)


# ---- the run --------------------------------------------------------------------------------------------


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
    """Steps 1 to 10 of §7 for one run.

    State lives under ``skywatch.paths.state_paths(data_dir)``. The baselines and the ledger are always read
    (mode-guarded) and written only when ``persist``; the offers are never written here. Raises
    StateModeError and StateFileError from the stores.
    """
    now = ensure_utc(now)
    run_day = today_utc(now)
    ctx = TripContext.from_settings(settings, date.fromisoformat(run_day))
    universe = trip_universe(catalog, ctx)

    data_dir = Path(data_dir)
    check_data_dir(data_dir, mode)
    paths = state_paths(data_dir)
    baselines = load_baselines(paths.baselines, mode=mode, window_days=settings.history.window_days)
    ledger = load_ledger(paths.alerts_ledger, mode=mode)
    store = ingest.offers
    if store is None:
        store = load_offers(paths.offers, mode=mode)
        store.prune(universe)

    derived = {
        trip.key: derive_trip(trip, store, settings, ctx, now=now, checked=ingest.checked, mode=mode)
        for trip in universe
    }
    for trip in universe:
        info = derived[trip.key]
        if info.fresh and info.fare is not None:
            baselines.observe(trip, run_day, info.fare.price_usd)
    baselines.trim(run_day, universe)

    trips = {trip.key: _score(trip, derived[trip.key], baselines, settings, ctx, run_day) for trip in universe}
    provisional = provisional_value_scores(
        ProvisionalInput(trip.key, trip.trip, trip.fare.price_usd, trip.distance_km)
        for trip in trips.values()
        if trip.fare is not None
    )
    for key, (score, color) in provisional.items():
        trips[key].provisional_value_score = score
        trips[key].provisional_color = color

    coverage = compute_coverage(catalog, trips)
    maturity = baseline_maturity_pct(coverage)
    fresh = sum(1 for trip in trips.values() if trip.fresh)

    deals = select_candidates(trips.values(), settings)
    new_deals = filter_new_deals(deals, ledger, settings.alerts, now=now)
    if new_deals and send_alerts and settings.alerts.enabled and not persist:
        log.warning("alerts: sending without persistence; the cooldown ledger does not record them")
    context = {
        "now": now,
        "run_day": run_day,
        "mode": mode,
        "dashboard_url": settings.dashboard_url,
        "health": _interim_health(telemetry),
        "coverage": dict(coverage),
        "baseline_maturity_pct": maturity,
        "candidates_total": len(deals),
    }
    channels = _dispatch(
        new_deals, notifier, context, settings=settings, secrets=secrets, catalog=catalog, send_alerts=send_alerts
    )
    sent_via = sorted(channel for channel, status in channels.items() if status == "sent")
    alerts_sent = len(new_deals) if sent_via else 0
    if telemetry is not None:
        for channel, status in channels.items():
            if status == "error":
                telemetry.note(f"{channel}: {plural(len(new_deals), 'alert')} could not be sent (the log says why)")
    log.info(
        "engine: %d trips, %d with a fare, %d verified, %d fresh, %d candidates, %d new, alerts=%s",
        coverage["trips_total"],
        coverage["trips_with_fares"],
        coverage["trips_verified"],
        fresh,
        len(deals),
        len(new_deals),
        channels,
    )

    if persist:
        save_baselines(paths.baselines, baselines, mode=mode, now=now)
        if alerts_sent:
            ledger.record(entries_for_deals(new_deals, now=now, channels=sent_via))
            ledger.prune(now, settings.alerts.ledger_retention_days)
            save_ledger(paths.alerts_ledger, ledger, mode=mode, now=now)

    if telemetry is not None:
        telemetry.add_stage(
            "engine",
            trips=coverage["trips_total"],
            with_fare=coverage["trips_with_fares"],
            verified=coverage["trips_verified"],
            fresh=fresh,
        )
        telemetry.add_stage("alerts", candidates=len(deals), new=len(new_deals), sent=alerts_sent)

    return EngineResult(
        trips=trips,
        deals=deals,
        new_deals=new_deals,
        alerts_sent=alerts_sent,
        alert_channels=channels,
        coverage=coverage,
        baseline_maturity_pct=maturity,
        run_day=run_day,
        ctx=ctx,
    )
