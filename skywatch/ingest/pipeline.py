"""Ingestion of one run (ARCHITECTURE.md §2 step 5, §5.7).

`run_ingestion` loads and prunes the stored offers, decides whether to send (`kiwi.enabled` first, then the live
guard), plans the trips, runs the search loop over one HttpClient, reports it to the telemetry recorder and saves
the offers. It never raises for a failure of the source: the loop stops by its own rules, and an unexpected
exception inside it is contained here.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from ..config import live_lookups_allowed
from ..history.baselines import load_baselines
from ..history.offers import freshness, load_offers, save_offers
from ..models import IngestResult, LookupRecord, split_trip_key
from ..paths import state_paths
from ..telemetry import bundle_mode_for
from ..timeutil import iso_utc, today_utc
from ..trips import TripContext, trip_universe
from ..words import plural
from .http import HttpClient, scrub
from .kiwi import PROVIDER_NAME, KiwiProvider
from .plan import current_deals, plan_trips
from .provider import ProviderState, provider_status

if TYPE_CHECKING:
    import httpx

    from ..catalog import Catalog
    from ..config import Settings
    from ..history.offers import OfferStore
    from ..models import RunMode
    from ..telemetry import TelemetryRecorder
    from ..trips import Trip

log = logging.getLogger(__name__)

_DISABLED_NOTE = "kiwi is disabled in settings"
_GUARD_NOTE = "live searches are off outside CI (set SKYWATCH_ALLOW_LIVE=1 to override)"


def run_ingestion(
    settings: Settings,
    catalog: Catalog,
    *,
    data_dir: Path,
    now: datetime,
    mode: RunMode,
    telemetry: TelemetryRecorder | None,
    transport: httpx.BaseTransport | None = None,
    env: Mapping[str, str] | None = None,
    persist: bool = True,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> IngestResult:
    """The searches of one run; returns the stored offers and how the run ended.

    Raises ValueError for a mock or demo run without a transport, before anything else. StateFileError and
    StateModeError of the state files propagate.
    """
    if mode in ("mock", "demo") and transport is None:
        raise ValueError(f"a {mode} run needs the transport of the fake source and never opens a socket")
    today = today_utc(now)
    ctx = TripContext.from_settings(settings, date.fromisoformat(today))
    universe = trip_universe(catalog, ctx)
    bundle_mode = bundle_mode_for(mode)
    paths = state_paths(data_dir)
    store = load_offers(paths.offers, mode=bundle_mode)
    baselines = load_baselines(paths.baselines, mode=bundle_mode, window_days=settings.history.window_days)
    restarted = store.prune(universe)
    if restarted:
        note = (
            f"{plural(len(restarted), 'trip')} started again without stored prices ({_by_slot(restarted)}): "
            "a trip rule or an airport changed"
        )
        log.warning("offers: %s", note)
        if telemetry is not None:
            telemetry.note(note)

    lookups: list[LookupRecord] = []

    def report(record: LookupRecord) -> None:
        lookups.append(record)
        log.info("%s", _lookup_line(record))
        if telemetry is not None:
            telemetry.record_lookup(record)

    if not settings.kiwi.enabled:
        state = ProviderState(stop_reason="disabled", notes=[_DISABLED_NOTE])
    elif mode in ("live", "dry_run") and not live_lookups_allowed(env):
        state = ProviderState(stop_reason="disabled", notes=[_GUARD_NOTE])
    else:
        deals = current_deals(universe, store, baselines, settings, ctx, now=now, today=today)
        trips = plan_trips(universe, store, deals)
        state = _run_provider(
            settings, ctx, trips, store, report, transport, at=iso_utc(now), sleep=sleep, clock=clock
        )
    status = provider_status(state.stop_reason, answered=state.answered)
    # Reported before anything else that can fail, so the gate can judge the run even when saving fails.
    if telemetry is not None:
        telemetry.set_provider_status(PROVIDER_NAME, status, error=state.last_error, crashed=state.crashed)
        telemetry.set_lookup_run(
            stop_reason=state.stop_reason,
            loop_seconds=state.loop_seconds,
            trips_checked=len(state.checked),
            trips_priced=len(state.priced),
        )
        for note in state.notes:
            telemetry.note(note)
        telemetry.add_stage(
            "lookups",
            requests=state.requests,
            trips_checked=len(state.checked),
            trips_priced=len(state.priced),
        )
    log.info(
        "%s: %s, stopped on %s after %s in %.1f s",
        PROVIDER_NAME,
        status,
        state.stop_reason or "an exception",
        plural(state.requests, "request"),
        state.loop_seconds,
    )
    for note in state.notes:
        log.warning("%s: %s", PROVIDER_NAME, note)
    if persist:
        save_offers(paths.offers, store, mode=bundle_mode, now=now)
    if telemetry is not None:
        telemetry.set_freshness(freshness(store, universe, ctx=ctx, now=now, ttl_hours=settings.state.fare_ttl_hours))
    return IngestResult(
        offers=store,
        checked=frozenset(state.checked),
        lookups=lookups,
        provider=PROVIDER_NAME,
        provider_status=status,
        stop_reason=state.stop_reason,
        requests=state.requests,
        trips_priced=len(state.priced),
        loop_seconds=state.loop_seconds,
    )


def _by_slot(keys: Iterable[str]) -> str:
    """How many of the trips each slot has: 'break_8@spring-2027: 2, long_weekend: 1'."""
    counts = Counter(split_trip_key(key)[1] for key in keys)
    return ", ".join(f"{slot}: {count}" for slot, count in sorted(counts.items()))


def _run_provider(
    settings: Settings,
    ctx: TripContext,
    trips: Sequence[Trip],
    store: OfferStore,
    report: Callable[[LookupRecord], None],
    transport: httpx.BaseTransport | None,
    *,
    at: str,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> ProviderState:
    """Run the search loop over one HttpClient, closed in every case; an exception inside the loop is contained."""
    kiwi = settings.kiwi
    client = HttpClient(
        base_url=kiwi.base_url,
        user_agent=kiwi.user_agent,
        timeout_seconds=kiwi.timeout_seconds,
        transport=transport,
        clock=clock,
    )
    provider = KiwiProvider(settings, ctx, client, clock=clock, sleep=sleep)
    try:
        provider.run(trips, store, at=at, report=report)
    except Exception as exc:
        log.debug("%s: provider exception", PROVIDER_NAME, exc_info=True)
        state = provider.state
        state.crashed = True
        name, message = type(exc).__name__, scrub(str(exc))
        note = f"provider failed: {name}: {message}" if message else f"provider failed: {name}"
        state.notes.append(note)
        state.last_error = note
    finally:
        client.close()
    return provider.state


def _lookup_line(record: LookupRecord) -> str:
    """The INFO line of one request. It holds no URL and no body."""
    if record.trip is None:
        what, found = "opening the session", record.signal or ("ok" if record.error is None else "failed")
    else:
        what = f"{record.trip}{' follow-up' if record.follow_up else ''} [{record.search}]"
        found = record.outcome or record.signal or "ok"
        if record.outcome in ("found", "empty"):
            cheapest = "" if record.cheapest is None else f", cheapest ${record.cheapest}"
            found += f" ({record.fitting} of {record.results} fit{cheapest})"
    error = "" if record.error is None else f"; {record.error}"
    return f"request {record.seq}: {what} -> {found}, {record.latency_ms} ms{error}"
