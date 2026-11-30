"""Ingestion orchestrator (ARCHITECTURE.md §2, §5, §13).

``run_ingestion`` runs, in order:

1. **Stage 1 bulk discovery**: for every origin, each endpoint in ``travelpayouts.bulk.endpoints``
   (``prices_for_dates`` and/or ``get_latest_prices``) without a destination, up to ``max_pages``.
2. **Stage 2 gap-fill**: targeted ``prices_for_dates`` calls for monitored routes that Stage 1 did
   not give a strict fare, in §5.5 rotation order, until ``max_requests_per_run`` requests or
   ``time_budget_seconds`` (measured from the start of Stage 2), whichever comes first.
3. **SerpApi enrichment** (only with ``SERPAPI_KEY``, ``serpapi.enabled`` and ``allow_serpapi``):
   1-2 rotating origins per run within the telemetry quota guard (§5.7).

Every row goes through the same normalizer; the result is deduped per (route, depart, return).
Provider problems never raise: they show up as provider statuses, telemetry and notes. Only the
demo-pollution guard (a state file of another mode, or a non-live run on the live ``data/`` dir)
raises ``StateModeError``, exactly like the engine.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import httpx

from ..catalog import Catalog
from ..config import Secrets, Settings
from ..history.statefile import check_data_dir
from ..models import Fare, IngestResult, ProviderStatus, RouteCheck, split_route_key
from ..paths import state_paths
from ..telemetry import TelemetryRecorder
from ..timeutil import ensure_utc, iso_utc
from . import serpapi as serp
from . import travelpayouts as tp
from .http import ProviderClient, RateLimiter
from .normalize import Normalizer, dedup_fares
from .scan_state import ScanState

log = logging.getLogger(__name__)

USER_AGENT = "SkyWatch/1.0 (personal flight-deal monitor)"
SERPAPI_RPM = 30


@dataclass(slots=True)
class _Run:
    """Mutable per-run accumulator shared by the stages."""

    settings: Settings
    catalog: Catalog
    telemetry: TelemetryRecorder
    now: datetime
    sleep: Callable[[float], Awaitable[None]]
    clock: Callable[[], float]
    transport: httpx.AsyncBaseTransport | None
    rng: random.Random
    norm: Normalizer
    scan: ScanState
    fares: list[Fare] = field(default_factory=list)
    route_checks: dict[str, RouteCheck] = field(default_factory=dict)
    counts: Counter[str] = field(default_factory=Counter)


def _status_from(http: ProviderClient) -> ProviderStatus:
    if http.stopped:
        return "error"
    if http.requests == 0:
        return "skipped"
    if http.failures == 0:
        return "ok"
    return "error" if http.failures >= http.requests else "degraded"


# ------------------------------------------------------------------------------------------------
# Travelpayouts
# ------------------------------------------------------------------------------------------------
async def _stage1(run: _Run, api: tp.TravelpayoutsAPI) -> set[str]:
    """Bulk sweep. Returns the route keys that already have a strict fare."""
    endpoints = [e for e in run.settings.travelpayouts.bulk.endpoints if e in tp.PATHS]
    unknown = [e for e in run.settings.travelpayouts.bulk.endpoints if e not in tp.PATHS]
    if unknown:
        run.telemetry.note(f"unknown bulk endpoints ignored: {', '.join(map(str, unknown))}")
    jobs = [(origin, ep) for origin in run.settings.origins for ep in endpoints]
    results = await asyncio.gather(*(api.bulk(ep, origin) for origin, ep in jobs), return_exceptions=True)
    strict: set[str] = set()
    requests = fares = 0
    for (origin, ep), res in zip(jobs, results):
        if isinstance(res, BaseException):
            log.error("stage 1 %s %s failed: %r", ep, origin, res)
            run.telemetry.note(f"bulk {ep} {origin} failed internally ({type(res).__name__})")
            continue
        requests += res.requests
        adapt = run.norm.tp_dates if ep == tp.ENDPOINT_DATES else run.norm.tp_latest
        for row in res.rows:
            fare = adapt(row, queried_origin=origin)
            if fare is None:
                continue
            run.fares.append(fare)
            fares += 1
            if fare.window == "strict":
                strict.add(fare.key)
    run.counts["bulk_requests"] += requests
    run.counts["fares_bulk"] += fares
    run.telemetry.add_stage("bulk", requests=requests, fares=fares)
    return strict


async def _stage2(run: _Run, api: tp.TravelpayoutsAPI, strict: set[str]) -> None:
    """Targeted, budgeted gap-fill in rotation order (§5.5)."""
    g = run.settings.travelpayouts.gapfill
    if not g.enabled:
        run.telemetry.note("gap-fill disabled in settings")
        return
    queue = run.scan.gapfill_queue(run.catalog, now=run.now, exclude=strict, backoff_hours=g.miss_backoff_hours)
    max_requests = max(0, int(g.max_requests_per_run))
    budget = float(g.time_budget_seconds)
    t0 = run.clock()
    cursor = 0  # next queue position (shared by the workers; asyncio is single-threaded)
    inflight = 0
    checked = found = fares = 0
    exhausted = False

    async def worker() -> None:
        nonlocal cursor, inflight, checked, found, fares, exhausted
        while cursor < len(queue):
            if api.http.stopped or api.http.circuit_open:
                return
            if checked + inflight >= max_requests or run.clock() - t0 >= budget:
                exhausted = True
                return
            key = queue[cursor]
            cursor += 1
            origin, city = split_route_key(key)
            inflight += 1
            try:
                res = await api.route(origin, city)
            finally:
                inflight -= 1
            if res.skipped:  # provider stopped meanwhile: the route was not checked
                return
            outcome: RouteCheck
            if not res.ok:
                outcome = "error"
            else:
                outcome = "empty"
                for row in res.payload["data"]:
                    fare = run.norm.tp_dates(row, queried_origin=origin) if isinstance(row, dict) else None
                    if fare is None:
                        continue
                    run.fares.append(fare)
                    fares += 1
                    if fare.key == key:
                        outcome = "found"
            run.route_checks[key] = outcome
            run.scan.record(key, outcome, run.now)
            checked += 1
            if outcome == "found":
                found += 1

    workers = max(1, int(run.settings.travelpayouts.concurrency))
    if queue and not api.http.stopped:
        await asyncio.gather(*(worker() for _ in range(workers)))

    pending = len(queue) - checked
    exhausted = exhausted and pending > 0
    counts: dict[str, int | bool] = {
        "requests": checked,
        "routes_checked": checked,
        "routes_found": found,
        "routes_pending": pending,
        "budget_exhausted": exhausted,
    }
    if api.http.stopped and pending:
        counts["skipped_auth"] = pending
        run.counts["gapfill_skipped_auth"] += pending
    if api.http.circuit_open and pending:
        run.telemetry.note(f"gap-fill stopped by the circuit breaker; {pending} routes left for next run")
    if exhausted:
        run.telemetry.note(f"gap-fill budget reached after {checked} requests; {pending} routes pending")
    run.telemetry.add_stage("gapfill", **counts)
    run.counts["gapfill_requests"] += checked
    run.counts["routes_checked"] += checked
    run.counts["routes_found"] += found
    run.counts["routes_pending"] += pending
    run.counts["fares_gapfill"] += fares
    run.counts["budget_exhausted"] = int(exhausted)


async def _travelpayouts(run: _Run, token: str | None) -> ProviderStatus:
    if not token:
        run.telemetry.set_provider_status("travelpayouts", "not_configured")
        run.telemetry.note("TRAVELPAYOUTS_TOKEN not configured: no Travelpayouts requests were made")
        return "not_configured"
    cfg = run.settings.travelpayouts
    headers = {"X-Access-Token": token, "Accept": "application/json", "User-Agent": USER_AGENT}
    async with httpx.AsyncClient(
        transport=run.transport, timeout=cfg.timeout_seconds, headers=headers, follow_redirects=True
    ) as client:
        http = ProviderClient(
            provider=tp.PROVIDER,
            client=client,
            telemetry=run.telemetry,
            limiter=RateLimiter(cfg.requests_per_minute, clock=run.clock, sleep=run.sleep),
            concurrency=cfg.concurrency,
            max_retries=cfg.max_retries,
            backoff_base=cfg.backoff_base_seconds,
            backoff_max=cfg.backoff_max_seconds,
            sleep=run.sleep,
            clock=run.clock,
            rng=run.rng,
            secrets=(token,),
        )
        api = tp.TravelpayoutsAPI(http, run.settings)
        try:
            strict = await _stage1(run, api)
            await _stage2(run, api, strict)
        except Exception as exc:  # never let a provider problem escape
            log.exception("travelpayouts ingestion failed")
            run.telemetry.note(f"travelpayouts ingestion failed internally ({type(exc).__name__})")
            run.telemetry.set_provider_status("travelpayouts", "error", error=f"internal: {type(exc).__name__}")
            return "error"
    if http.limiter.halvings:
        run.telemetry.note(f"Travelpayouts rate limiter halved {http.limiter.halvings}x after HTTP 429 (now {http.limiter.rpm:g} rpm)")
    status = _status_from(http)
    error = None
    if http.stopped:
        error = "auth: token rejected (HTTP 401/403); Travelpayouts calls stopped for this run"
        run.telemetry.note(error)
    elif status == "error":
        error = "all requests failed"
    run.telemetry.set_provider_status("travelpayouts", status, error=error)
    return status


# ------------------------------------------------------------------------------------------------
# SerpApi
# ------------------------------------------------------------------------------------------------
async def _serpapi(run: _Run, key: str | None, allow: bool) -> ProviderStatus:
    cfg = run.settings.serpapi
    if not cfg.enabled:
        status: ProviderStatus = "disabled"
    elif not key:
        status = "not_configured"
    elif not allow:
        status = "skipped"
        run.telemetry.note("SerpApi skipped (dry run protects the quota)")
    else:
        allowance = run.telemetry.serpapi_allowance(run.now)
        if allowance <= 0:
            status = "quota_exhausted" if cfg.origins_per_run > 0 else "skipped"
            if status == "quota_exhausted":
                q = run.telemetry.serpapi_quota()
                run.telemetry.note(
                    f"SerpApi quota guard: {q['used_today']}/{q['daily_cap']} today, "
                    f"{q['used_this_month']}/{q['monthly_cap']} this month; no calls this run"
                )
        else:
            status = await _serpapi_calls(run, key, allowance)
    if status not in ("error",):
        run.telemetry.set_provider_status("serpapi", status)
    return status


async def _serpapi_calls(run: _Run, key: str, allowance: int) -> ProviderStatus:
    cfg = run.settings.serpapi
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    start = run.telemetry.serpapi_next_origin_index
    plan = serp.rotation(list(run.settings.origins), start, allowance)
    attempted = failures = fares = received = 0
    searched: list[str] = []
    dropped: Counter[str] = Counter()
    countries: Counter[str] = Counter()
    nights: Counter[int] = Counter()
    async with httpx.AsyncClient(
        transport=run.transport, timeout=cfg.timeout_seconds, headers=headers, follow_redirects=True
    ) as client:
        http = ProviderClient(
            provider=serp.PROVIDER,
            client=client,
            telemetry=run.telemetry,
            limiter=RateLimiter(SERPAPI_RPM, clock=run.clock, sleep=run.sleep),
            concurrency=1,
            max_retries=serp.MAX_RETRIES,
            backoff_base=run.settings.travelpayouts.backoff_base_seconds,
            backoff_max=run.settings.travelpayouts.backoff_max_seconds,
            sleep=run.sleep,
            clock=run.clock,
            rng=run.rng,
            secrets=(key,),
        )
        api = serp.SerpApiExplore(http, run.settings, key)
        try:
            for origin in plan:
                if http.stopped:
                    break
                run.telemetry.consume_serpapi(run.now, 1)  # count before calling: crash-safe guard
                attempted += 1
                res = await api.explore(origin)
                if res.attempts > 1:
                    run.telemetry.consume_serpapi(run.now, res.attempts - 1)
                if not res.ok:
                    failures += 1
                    continue
                searched.append(origin)
                for row in serp.destinations(res.payload):
                    received += 1
                    n = serp.trip_nights(row)
                    if n is not None:
                        nights[n] += 1
                    before = {k: v for k, v in run.norm.stats.items() if k.startswith("rejected_")}
                    fare = run.norm.serpapi(row, queried_origin=origin)
                    if fare is not None:
                        run.fares.append(fare)
                        fares += 1
                        continue
                    reason = next(
                        (k.removeprefix("rejected_") for k, v in run.norm.stats.items()
                         if k.startswith("rejected_") and v != before.get(k, 0)),
                        "unknown",
                    )
                    dropped[reason] += 1
                    if reason == "unmonitored":
                        countries[str(row.get("country") or "unknown")] += 1
        except Exception as exc:  # never let a provider problem escape
            log.exception("serpapi enrichment failed")
            run.telemetry.note(f"SerpApi enrichment failed internally ({type(exc).__name__})")
            failures = max(failures, attempted or 1)
        finally:
            run.telemetry.serpapi_next_origin_index = start + attempted
    run.telemetry.add_stage("serpapi", requests=http.requests, fares=fares)
    if searched:
        summary = serp.diagnostics_note(searched, received, fares, dropped, countries, nights)
        log.info(summary)
        run.telemetry.note(summary)
    run.counts["serpapi_requests"] += http.requests
    run.counts["fares_serpapi"] += fares
    if http.stopped:
        run.telemetry.set_provider_status("serpapi", "error", error="auth: SERPAPI_KEY rejected (HTTP 401/403)")
        return "error"
    if failures and failures >= attempted:
        run.telemetry.set_provider_status("serpapi", "error", error="all SerpApi requests failed")
        return "error"
    return "degraded" if failures else "ok"


# ------------------------------------------------------------------------------------------------
# Entry point
# ------------------------------------------------------------------------------------------------
async def run_ingestion(
    settings: Settings,
    secrets: Secrets,
    catalog: Catalog,
    *,
    data_dir: Path,
    telemetry: TelemetryRecorder,
    now: datetime,
    transport: httpx.AsyncBaseTransport | None = None,
    persist: bool = True,
    allow_serpapi: bool = True,
    sleep: Callable[[float], Awaitable[None]] | None = None,
    clock: Callable[[], float] | None = None,
) -> IngestResult:
    """Collect qualifying long-weekend fares for every monitored route (see module docstring).

    ``scan_state.json`` is read from ``data_dir`` and written back only when ``persist`` is True;
    its ``mode`` is the telemetry recorder's bundle mode (live / mock / demo).
    """
    now = ensure_utc(now).replace(microsecond=0)
    mode = telemetry.bundle_mode
    data_dir = Path(data_dir)
    check_data_dir(data_dir, mode)
    scan_path = state_paths(data_dir).scan_state
    scan = ScanState.load(scan_path, mode=mode)

    run = _Run(
        settings=settings,
        catalog=catalog,
        telemetry=telemetry,
        now=now,
        sleep=sleep or asyncio.sleep,
        clock=clock or time.monotonic,
        transport=transport,
        rng=random.Random(int(now.timestamp())),
        norm=Normalizer(catalog=catalog, search=settings.search, today=now.date(), observed_at=iso_utc(now)),
        scan=scan,
    )
    provider_status: dict[str, ProviderStatus] = {
        "travelpayouts": await _travelpayouts(run, secrets.travelpayouts_token),
        "serpapi": await _serpapi(run, secrets.serpapi_key, allow_serpapi),
    }

    fares = dedup_fares(run.fares)
    per_origin = Counter(f.origin for f in fares)
    for origin in settings.origins:
        telemetry.add_origin_fares(origin, per_origin.get(origin, 0))

    if persist:
        try:
            scan.save(scan_path, mode=mode, now=now, valid_keys=catalog.route_keys())
        except OSError as exc:
            log.error("cannot write %s: %s", scan_path, exc)
            telemetry.note(f"scan_state.json not saved ({type(exc).__name__})")

    stats = Counter(run.norm.stats)
    stats.update(run.counts)
    stats["fares_total"] = len(fares)
    stats["routes_with_fares"] = len({f.key for f in fares})
    log.info(
        "ingest: %d fares on %d routes (travelpayouts=%s, serpapi=%s)",
        len(fares),
        stats["routes_with_fares"],
        provider_status["travelpayouts"],
        provider_status["serpapi"],
    )
    return IngestResult(
        fares=fares,
        route_checks=dict(sorted(run.route_checks.items())),
        provider_status=provider_status,
        stats={k: int(v) for k, v in sorted(stats.items())},
    )
