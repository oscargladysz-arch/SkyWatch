"""Shared builders for the tests of the engine, the alerts and the exporter (ARCHITECTURE.md §14).

Import as ``from tests.fixtures.engine.factory import ...``. The module re-exports the helpers of
``tests/fixtures/core.py``. It imports ``skywatch.engine`` and ``skywatch.alerts`` only inside the helpers that
need them, so importing it never needs either.

The reference run is the one of the examples of §7.4 and §8: it starts at ``NOW`` (2027-01-20T16:17:12Z). Tests never
read the clock.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from skywatch.catalog import Catalog
from skywatch.colors import score_color
from skywatch.config import Secrets, Settings
from skywatch.history.offers import OfferStore
from skywatch.links import google_flights_link
from skywatch.models import (
    BundleMode,
    ChannelStatus,
    Fare,
    FareSource,
    IngestResult,
    NoDataReason,
    Offer,
    TripStatus,
)
from skywatch.scoring import baseline_stats, classify_tier, compute_drop_pct, deal_score, round_half_up
from skywatch.timeutil import iso_utc
from skywatch.trips import Trip, TripContext, slot_label, slot_options, trip_universe
from tests.fixtures.core import (
    NOW,
    RUN_AT,
    RUN_DAY,
    TODAY,
    make_ctx,
    make_flight,
    make_offer,
    make_settings,
    make_store,
    make_trip,
    small_catalog,
    small_catalog_doc,
)

if TYPE_CHECKING:
    from skywatch.engine import EngineResult, Notifier, ScoredTrip

__all__ = [
    "EARLIER_AT",
    "FIXTURE_DIR",
    "NOW",
    "RUN_AT",
    "RUN_DAY",
    "SCENARIO_RUNS",
    "TODAY",
    "FakeNotifier",
    "make_ctx",
    "make_fare",
    "make_flight",
    "make_ingest",
    "make_offer",
    "make_scored",
    "make_settings",
    "make_store",
    "make_trip",
    "small_catalog",
    "small_catalog_doc",
    "small_scenario",
    "synthetic_result",
    "telemetry_doc_fixture",
]

FIXTURE_DIR = Path(__file__).resolve().parent
EARLIER_AT = "2027-01-17T23:17:02Z"  # the run before the reference run


def _fare(trip: Trip, offer: Offer, observed_at: str, source: FareSource, settings: Settings) -> Fare:
    return Fare(
        city=trip.city,
        trip=trip.trip_type,
        slot=trip.slot.id,
        break_id=trip.slot.break_id,
        offer=offer,
        source=source,
        observed_at=observed_at,
        google_flights_link=google_flights_link(
            settings.origins,
            trip.airports,
            offer.depart_date,
            offer.inbound.departs[:10],
            market=settings.search.market,
            currency=settings.search.currency,
        ),
    )


def _example_offer(trip: Trip, ctx: TripContext, price: int) -> Offer:
    """An offer that fits the trip: June 3 to 6, 2027, for a long weekend, else the first option of the break."""
    if trip.slot.break_id is None:
        depart, back = "2027-06-03", "2027-06-06"
    else:
        depart, back = (day.isoformat() for day in slot_options(trip.slot, ctx)[0])
    return make_offer(price, depart, back, dest=trip.airports[0])


def make_fare(
    key: str = "REK:long_weekend",
    price: int = 338,
    *,
    offer: Offer | None = None,
    observed_at: str = RUN_AT,
    source: FareSource = "kiwi",
    settings: Settings | None = None,
    catalog: Catalog | None = None,
) -> Fare:
    """The Fare that the engine builds for this trip and offer (§7.2).

    The defaults give the current fare of example 1 of §7.4: Reykjavik, June 3 to 6, 2027, from JFK. Without an
    `offer` the trip gets one at `price` that fits it. The trip must be in the universe of `catalog` (the small
    catalog by default) on the day of NOW.
    """
    settings = settings or make_settings()
    ctx = make_ctx(NOW.date(), settings)
    trip = make_trip(key, catalog=catalog, ctx=ctx)
    return _fare(trip, offer or _example_offer(trip, ctx, price), observed_at, source, settings)


def make_scored(
    key: str = "REK:long_weekend",
    price: int | None = 338,
    *,
    median: float | None = 458.0,
    sample_days: int = 6,
    status: TripStatus | None = None,
    fresh: bool = True,
    offer: Offer | None = None,
    alternatives: Sequence[Offer] = (),
    no_data_reason: NoDataReason | None = None,
    source: FareSource = "kiwi",
    settings: Settings | None = None,
    catalog: Catalog | None = None,
) -> ScoredTrip:
    """A ScoredTrip with the fare of make_fare, scored against `median` the way the engine scores it.

    The defaults give the trip of example 1 of §7.4: 338 against a median of 458.0, so drop 26.2, deal
    score 82.8 and GREAT_DEAL. `offer` replaces the offer and its price. With neither an offer nor a price the trip has
    no fare. `status` defaults to NO_DATA without a fare, to VERIFIED when there is a median and `sample_days`
    reaches history.min_baseline_days, and to WARMING_UP otherwise. Only a VERIFIED trip gets scores, and only a
    trip without a fare gets a `no_data_reason` (`not_checked` by default). Its `checked_at` is the start of the run
    (EARLIER_AT when not `fresh`) for `no_itinerary`, a time past the TTL for `stale` and `lookup_failed`, and None
    for `not_checked`. The baseline and the series are those of `sample_days` weekly samples at the median; the
    series also holds the run day's price when the fare is fresh. A trip with a fare has the provisional score 50.0.
    """
    from skywatch.engine import ScoredTrip

    settings = settings or make_settings()
    ctx = make_ctx(NOW.date(), settings)
    trip = make_trip(key, catalog=catalog, ctx=ctx)
    observed_at = RUN_AT if fresh else EARLIER_AT
    fare = None
    if offer is not None or price is not None:
        fare = _fare(trip, offer or _example_offer(trip, ctx, price or 0), observed_at, source, settings)
    baseline = None
    series: dict[str, int] = {}
    if median is not None and sample_days > 0:
        level = int(round_half_up(median, 0))
        baseline = {
            "median": float(median),
            "p25": float(median),
            "min": level,
            "max": level,
            "sample_days": sample_days,
        }
        series = {(NOW.date() - timedelta(days=7 * k)).isoformat(): level for k in range(sample_days, 0, -1)}
    if fare is not None and fresh:
        series[RUN_DAY] = fare.price_usd
    reason: NoDataReason | None = None
    checked_at = None if fare is None else fare.observed_at
    if fare is None:
        reason = no_data_reason or "not_checked"
        if reason == "no_itinerary":
            checked_at = observed_at
        elif reason in ("stale", "lookup_failed"):
            checked_at = iso_utc(NOW - timedelta(hours=settings.state.fare_ttl_hours + 1))
    if status is None:
        if fare is None:
            status = "NO_DATA"
        elif baseline is not None and sample_days >= settings.history.min_baseline_days:
            status = "VERIFIED"
        else:
            status = "WARMING_UP"
    scored = ScoredTrip(
        key=trip.key,
        city=trip.city,
        iso2=trip.iso2,
        slot=trip.slot.id,
        trip=trip.trip_type,
        break_id=trip.slot.break_id,
        label=slot_label(trip.slot, ctx),
        status=status,
        no_data_reason=reason,
        fare=fare,
        fresh=fare is not None and fresh,
        alternatives=list(alternatives),
        checked_at=checked_at,
        baseline=baseline,
        sample_days=0 if baseline is None else sample_days,
        drop_pct=None,
        deal_score=None,
        tier=None,
        color=None,
        provisional_value_score=None if fare is None else 50.0,
        provisional_color=None if fare is None else score_color(50.0),
        series=series,
        distance_km=trip.distance_km,
        max_travel_minutes=trip.max_travel_minutes,
        self_transfer=trip.self_transfer,
    )
    if status == "VERIFIED" and fare is not None and median is not None:
        scored.drop_pct = compute_drop_pct(median, fare.price_usd)
        scored.deal_score = deal_score(scored.drop_pct, settings.scoring.clamp_pct)
        scored.tier = classify_tier(scored.drop_pct)
        scored.color = score_color(scored.deal_score)
    return scored


def make_ingest(store: OfferStore | None, checked: Collection[str] = ()) -> IngestResult:
    """The IngestResult of a run that ended with `store` and answered the trips with the keys `checked`, as the
    engine receives it; None is a failed ingestion."""
    failed = IngestResult.failed()
    if store is None:
        return failed
    return replace(
        failed,
        offers=store,
        checked=frozenset(checked),
        provider_status="ok",
        stop_reason="request_budget",
        requests=len(checked) + 2,
        trips_priced=len(checked),
    )


class FakeNotifier:
    """A Notifier that records its calls and answers fixed statuses (default: Telegram sent, email not configured)."""

    def __init__(self, statuses: Mapping[str, ChannelStatus] | None = None, *, raises: bool = False) -> None:
        self.statuses: dict[str, ChannelStatus] = (
            dict(statuses) if statuses is not None else {"telegram": "sent", "email": "not_configured"}
        )
        self.raises = raises
        self.calls: list[tuple[list[ScoredTrip], dict[str, Any]]] = []

    def dispatch(self, deals: list[ScoredTrip], context: dict[str, Any]) -> dict[str, ChannelStatus]:
        self.calls.append((list(deals), dict(context)))
        if self.raises:
            raise RuntimeError("notifier failed")
        return dict(self.statuses)

    @property
    def sent_keys(self) -> list[list[str]]:
        """The trip keys of every dispatch call, in call order."""
        return [[deal.key for deal in deals] for deals, _ in self.calls]


def telemetry_doc_fixture() -> dict[str, Any]:
    """The telemetry document of a first live run (`telemetry_doc.json`)."""
    return json.loads((FIXTURE_DIR / "telemetry_doc.json").read_text(encoding="utf-8"))


# ---- the scenario --------------------------------------------------------------------------------


class _ScenarioRun(NamedTuple):
    start: datetime
    answers: Mapping[str, tuple[tuple[int, str, str], ...]]  # trip key -> (price, day you leave, day you are back)
    failed: tuple[str, ...] = ()  # trips whose search got no answer


# The history of the examples 1 and 2 of §7.4 and a few more trips, one run per row. An answer replaces the
# offers the trip had. The last run is NOW.
_SCENARIO: tuple[_ScenarioRun, ...] = (
    _ScenarioRun(
        datetime(2026, 12, 8, 7, 17, 42, tzinfo=UTC), {"REK:long_weekend": ((461, "2027-06-03", "2027-06-06"),)}
    ),
    _ScenarioRun(
        datetime(2026, 12, 15, 8, 17, 20, tzinfo=UTC), {"REK:long_weekend": ((468, "2027-06-03", "2027-06-06"),)}
    ),
    _ScenarioRun(
        datetime(2026, 12, 22, 16, 17, 5, tzinfo=UTC),
        {
            "REK:long_weekend": ((452, "2027-06-03", "2027-06-06"), (555, "2027-04-08", "2027-04-11")),
            "TYO:break_11@spring-2027": ((1210, "2027-03-04", "2027-03-14"),),
        },
    ),
    _ScenarioRun(
        datetime(2026, 12, 29, 23, 17, 9, tzinfo=UTC),
        {
            "REK:long_weekend": ((471, "2027-06-03", "2027-06-06"), (489, "2027-03-04", "2027-03-07")),
            "TYO:break_11@spring-2027": ((1180, "2027-03-04", "2027-03-14"),),
        },
    ),
    _ScenarioRun(
        datetime(2027, 1, 6, 7, 17, 30, tzinfo=UTC),
        {
            "REK:long_weekend": ((449, "2027-06-03", "2027-06-06"), (502, "2027-08-19", "2027-08-22")),
            "LIM:break_8@spring-2027": ((631, "2027-03-04", "2027-03-11"), (650, "2027-03-05", "2027-03-12")),
            "NCE:break_8@spring-2027": ((720, "2027-03-05", "2027-03-12"),),
            "TYO:break_11@spring-2027": ((1150, "2027-03-04", "2027-03-14"),),
            "REK:break_8@postgrad-2027": ((640, "2027-05-17", "2027-05-24"),),
            "FUN:break_11@postgrad-2027": ((2443, "2027-05-20", "2027-06-06"),),
        },
    ),
    _ScenarioRun(
        datetime(2027, 1, 13, 8, 17, 15, tzinfo=UTC),
        {
            "REK:long_weekend": ((455, "2027-06-03", "2027-06-06"), (520, "2027-01-28", "2027-01-31")),
            "NCE:break_8@spring-2027": ((735, "2027-03-05", "2027-03-12"),),
        },
    ),
    _ScenarioRun(
        datetime(2027, 1, 17, 23, 17, 2, tzinfo=UTC),
        {
            "LIM:break_8@spring-2027": (
                (598, "2027-03-05", "2027-03-12"),
                (612, "2027-03-04", "2027-03-11"),
                (640, "2027-03-06", "2027-03-13"),
                (655, "2027-03-07", "2027-03-14"),
            ),
            "NCE:break_8@spring-2027": ((728, "2027-03-05", "2027-03-12"),),
            "TYO:break_11@spring-2027": ((1160, "2027-03-04", "2027-03-14"),),
            "REK:break_11@spring-2027": (),
        },
        failed=("FUN:break_11@spring-2027", "FUN:break_11@postgrad-2027"),
    ),
    _ScenarioRun(
        NOW,
        {
            "REK:long_weekend": (
                (338, "2027-06-03", "2027-06-06"),
                (361, "2027-06-10", "2027-06-13"),
                (489, "2027-03-04", "2027-03-07"),
                (495, "2027-03-11", "2027-03-14"),
                (502, "2027-08-19", "2027-08-22"),
            ),
            "NCE:break_8@spring-2027": ((731, "2027-03-05", "2027-03-12"),),
        },
    ),
)
SCENARIO_RUNS: tuple[datetime, ...] = tuple(run.start for run in _SCENARIO)


def small_scenario(
    data_dir: Path,
    *,
    settings: Settings | None = None,
    catalog: Catalog | None = None,
    mode: BundleMode = "live",
    notifier: Notifier | None = None,
) -> EngineResult:
    """Eight runs of the real engine on the small catalog, from 2026-12-08 to NOW; returns the last EngineResult.

    Before each run the scenario puts the answers of the run into the store and writes it to `data_dir`, as
    ingestion does; the engine keeps the baselines and the ledger in `data_dir`. After the last run:
    - `REK:long_weekend` is example 1 of §7.4 except for its preview score (§7.5) (in the small catalog it
      ranks alone): VERIFIED, fresh, GREAT_DEAL, the one alert of the scenario, with four other departure days.
    - `LIM:break_8@spring-2027` is example 2, WARMING_UP: two earlier days, three other departure days.
    - `NCE:break_8@spring-2027` (Monaco, a gateway nation) is VERIFIED, fresh and TYPICAL;
      `TYO:break_11@spring-2027` is VERIFIED and not fresh.
    - Every reason of §7.3: `REK:break_11@spring-2027` no_itinerary; `FUN:break_11@spring-2027` (never answered)
      and `FUN:break_11@postgrad-2027` (its answer is too old and the newest attempt failed) lookup_failed;
      `REK:break_8@postgrad-2027` stale; every other trip not_checked.
    Every run sends alerts through `notifier`, a FakeNotifier by default.
    """
    from skywatch.engine import process_run
    from skywatch.history.offers import save_offers
    from skywatch.paths import state_paths

    settings = settings or make_settings()
    catalog = catalog or small_catalog()
    notifier = notifier or FakeNotifier()
    path = state_paths(data_dir).offers
    store = OfferStore()
    result: EngineResult | None = None
    for run in _SCENARIO:
        at = iso_utc(run.start)
        trips = {trip.key: trip for trip in trip_universe(catalog, make_ctx(run.start.date(), settings))}
        store.prune(list(trips.values()))
        for key, offers in run.answers.items():
            trip = trips[key]
            store.put_answer(
                trip, [make_offer(price, depart, back, dest=trip.airports[0]) for price, depart, back in offers], at
            )
        for key in run.failed:
            store.put_failure(trips[key], at)
        save_offers(path, store, mode=mode, now=run.start)
        result = process_run(
            settings,
            Secrets(),
            catalog,
            make_ingest(store, run.answers.keys()),
            data_dir=data_dir,
            now=run.start,
            telemetry=None,
            send_alerts=True,
            persist=True,
            mode=mode,
            notifier=notifier,
        )
    assert result is not None
    return result


def synthetic_result(
    catalog: Catalog,
    *,
    fill: float = 1.0,
    run_day: str = TODAY.isoformat(),
    history_days: int = 60,
    settings: Settings | None = None,
) -> EngineResult:
    """A fast EngineResult for every trip of the universe of `catalog` on `run_day`, without the engine.

    A share `fill` of the trips is VERIFIED with a fresh fare, up to four alternatives and a series of
    `history_days` days that ends on the run day; the other trips are NO_DATA (`not_checked`). The run starts at
    07:17:42Z on `run_day`. The alert candidates come from skywatch.alerts.select; nothing is dispatched.
    """
    from skywatch.alerts.select import select_candidates
    from skywatch.engine import EngineResult, ScoredTrip, baseline_maturity_pct, compute_coverage

    settings = settings or make_settings()
    day = date.fromisoformat(run_day)
    start = datetime(day.year, day.month, day.day, 7, 17, 42, tzinfo=UTC)
    ctx = make_ctx(day, settings)
    options: dict[str, list[tuple[date, date]]] = {}
    trips: dict[str, ScoredTrip] = {}
    for i, trip in enumerate(trip_universe(catalog, ctx)):
        if trip.slot.id not in options:
            first_back: dict[date, date] = {}  # the shortest trip of each departure day
            for depart, back in slot_options(trip.slot, ctx):
                first_back.setdefault(depart, back)
            options[trip.slot.id] = list(first_back.items())
        common: dict[str, Any] = {
            "key": trip.key,
            "city": trip.city,
            "iso2": trip.iso2,
            "slot": trip.slot.id,
            "trip": trip.trip_type,
            "break_id": trip.slot.break_id,
            "label": slot_label(trip.slot, ctx),
            "distance_km": trip.distance_km,
            "max_travel_minutes": trip.max_travel_minutes,
            "self_transfer": trip.self_transfer,
        }
        dates = options[trip.slot.id]
        if (i * 7919) % 1000 >= fill * 1000:
            trips[trip.key] = ScoredTrip(
                **common,
                status="NO_DATA",
                no_data_reason="not_checked",
                fare=None,
                fresh=False,
                alternatives=[],
                checked_at=None,
                baseline=None,
                sample_days=0,
                drop_pct=None,
                deal_score=None,
                tier=None,
                color=None,
                provisional_value_score=None,
                provisional_color=None,
                series={},
            )
            continue
        price = 350 + (i * 37) % 1400
        minutes = (trip.min_travel_minutes, trip.min_travel_minutes + 25)
        chosen = [dates[(i + k) % len(dates)] for k in range(min(5, len(dates)))]
        offers = [
            make_offer(
                price + 11 * k,
                depart.isoformat(),
                back.isoformat(),
                origin=settings.origins[(i + k) % len(settings.origins)],
                dest=trip.airports[0],
                minutes=minutes,
                link=f"https://kiwi.com/u/test{i:04d}{k:02d}",
            )
            for k, (depart, back) in enumerate(chosen)
        ]
        fare = _fare(trip, offers[0], iso_utc(start), "kiwi", settings)
        series = {(day - timedelta(days=d)).isoformat(): price + (d * 13) % 90 for d in range(history_days)}
        series[run_day] = price
        baseline = baseline_stats([v for d, v in series.items() if d < run_day])
        verified = baseline is not None and baseline["sample_days"] >= settings.history.min_baseline_days
        drop = compute_drop_pct(baseline["median"], price) if verified and baseline is not None else None
        score = None if drop is None else deal_score(drop, settings.scoring.clamp_pct)
        trips[trip.key] = ScoredTrip(
            **common,
            status="VERIFIED" if verified else "WARMING_UP",
            no_data_reason=None,
            fare=fare,
            fresh=True,
            alternatives=offers[1:],
            checked_at=fare.observed_at,
            baseline=baseline,
            sample_days=0 if baseline is None else baseline["sample_days"],
            drop_pct=drop,
            deal_score=score,
            tier=None if drop is None else classify_tier(drop),
            color=None if score is None else score_color(score),
            provisional_value_score=63.7,
            provisional_color=score_color(63.7),
            series=series,
        )
    coverage = compute_coverage(catalog, trips)
    return EngineResult(
        trips=trips,
        deals=select_candidates(trips.values(), settings),
        new_deals=[],
        alerts_sent=0,
        alert_channels={"telegram": "disabled", "email": "disabled"},
        coverage=coverage,
        baseline_maturity_pct=baseline_maturity_pct(coverage),
        run_day=run_day,
        ctx=ctx,
    )
