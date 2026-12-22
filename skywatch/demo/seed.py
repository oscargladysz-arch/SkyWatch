"""The replayed demo history behind ``--seed-demo`` (ARCHITECTURE.md §11, §13).

``seed_demo`` gives a demo state root and the dashboard bundles weeks of history in seconds. It wipes the four
state files of the root, then replays ``days × runs_per_day`` runs of the real pipeline in ``demo`` mode, from
``now - days`` to ``now``. A replayed run is ``run_ingestion`` against the fake source of ``mock_api``,
``process_run`` without alerts, ``TelemetryRecorder.finalize`` and ``save_telemetry``, with the telemetry document
of the run before as the previous document. Each run has its own ``VirtualClock``, so nothing waits in real time.
Every run passes the same seed to the fake source, so only the day of observation moves the prices.

The run times follow GitHub's schedule: around 07, 16 and 23 UTC, at minute 17 plus a seeded delay of a few
minutes. Counted back from the newest run, one run in thirty uses the ``closed`` profile, so the telemetry shows a
run that the source blocked. The other runs, the newest among them, use ``mixed``. After the last run the bundles
are exported once, with ``now`` the start of that run, so ``summary.generated_at`` equals the ``started_at`` of the
newest run in the telemetry document.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ..catalog import Catalog
from ..config import Secrets, Settings
from ..engine import EngineResult, process_run
from ..export import export_bundles
from ..history.statefile import check_data_dir
from ..ingest.pipeline import run_ingestion
from ..paths import state_paths
from ..scoring import is_deal_tier
from ..telemetry import TelemetryRecorder, load_telemetry, save_telemetry
from ..timeutil import ensure_utc, iso_utc
from .draw import unit
from .mock_api import VirtualClock, mock_transport

log = logging.getLogger(__name__)

DEFAULT_DEMO_SEED = 1337

# UTC hours of the replayed runs: the first runs_per_day of these, in time order.
_RUN_HOURS: tuple[int, ...] = (7, 16, 23, 3, 11, 19)
_RUN_MINUTE = 17
_MAX_DELAY_SECONDS = 720


def _run_starts(now: datetime, days: int, runs_per_day: int, seed: int) -> list[datetime]:
    """The starts of the replayed runs, oldest first: the newest ``days × runs_per_day`` slots at or before ``now``."""
    hours = sorted(_RUN_HOURS[:runs_per_day])
    first = (now - timedelta(days=days + 1)).date()
    starts: list[datetime] = []
    for offset in range((now.date() - first).days + 1):
        day = first + timedelta(days=offset)
        for hour in hours:
            delay = int(unit(seed, "run delay", day.isoformat(), hour) * _MAX_DELAY_SECONDS)
            start = datetime(day.year, day.month, day.day, hour, _RUN_MINUTE, tzinfo=UTC) + timedelta(seconds=delay)
            if start <= now:
                starts.append(start)
    return starts[-days * runs_per_day :]


def _profile(runs_after: int) -> str:
    """The profile of the fake source for the run that has ``runs_after`` replayed runs after it."""
    return "closed" if runs_after % 30 == 20 else "mixed"


def _replay_run(
    settings: Settings, catalog: Catalog, data_dir: Path, start: datetime, *, profile: str, seed: int
) -> tuple[dict[str, Any], EngineResult]:
    """One run of the pipeline in demo mode that starts at ``start``; returns its telemetry document and engine
    result."""
    telemetry_path = state_paths(data_dir).telemetry
    clock = VirtualClock()
    recorder = TelemetryRecorder(settings, previous=load_telemetry(telemetry_path), started_at=start, mode="demo")
    ingest = run_ingestion(
        settings,
        catalog,
        data_dir=data_dir,
        now=start,
        mode="demo",
        telemetry=recorder,
        transport=mock_transport(catalog, settings, now=start, seed=seed, profile=profile, clock=clock),
        sleep=clock.sleep,
        clock=clock,
    )
    result = process_run(
        settings,
        Secrets(),
        catalog,
        ingest,
        data_dir=data_dir,
        now=start,
        telemetry=recorder,
        send_alerts=False,
        persist=True,
        mode="demo",
    )
    doc = recorder.finalize(
        finished_at=start + timedelta(seconds=round(clock.elapsed)),
        deals_found=len(result.deals),
        alerts_sent=result.alerts_sent,
        coverage=result.coverage,
        baseline_maturity_pct=result.baseline_maturity_pct,
    )
    save_telemetry(telemetry_path, doc)
    return doc, result


def seed_demo(
    settings: Settings,
    catalog: Catalog,
    *,
    now: datetime,
    data_dir: Path,
    web_out: Path,
    days: int = 45,
    runs_per_day: int = 3,
    seed: int = DEFAULT_DEMO_SEED,
) -> dict[str, Any]:
    """Replay ``days × runs_per_day`` demo runs into ``data_dir``, then export the bundles into ``web_out``.

    Returns ``{"runs", "trips_total", "verified", "warming_up", "no_data", "deals", "export"}``: the number of
    replayed runs, the trip counts by status after the last run, the number of VERIFIED trips in a deal tier after
    the last run (``summary.stats.deals_count``) and the counts of ``export_bundles``. Raises StateModeError when
    ``data_dir`` is the live data directory or inside it outside ``data/demo/``, and ValueError for ``days`` below
    1 or ``runs_per_day`` outside 1 to 6, both before any file is touched.
    """
    data_dir = Path(data_dir)
    check_data_dir(data_dir, "demo")
    if days < 1:
        raise ValueError(f"days must be at least 1, got {days}")
    if not 1 <= runs_per_day <= len(_RUN_HOURS):
        raise ValueError(f"runs_per_day must be 1 to {len(_RUN_HOURS)}, got {runs_per_day}")
    now = ensure_utc(now).replace(microsecond=0)
    for path in state_paths(data_dir).all():
        path.unlink(missing_ok=True)

    starts = _run_starts(now, days, runs_per_day, seed)
    doc: dict[str, Any] = {}
    result: EngineResult | None = None
    for index, start in enumerate(starts):
        profile = _profile(len(starts) - 1 - index)
        log.info("demo seed: run %d of %d at %s, profile %s", index + 1, len(starts), iso_utc(start), profile)
        doc, result = _replay_run(settings, catalog, data_dir, start, profile=profile, seed=seed)
    assert result is not None  # days and runs_per_day are at least 1, so at least one run was replayed

    export = export_bundles(settings, catalog, result, doc, out_dir=Path(web_out), mode="demo", now=starts[-1])
    coverage = result.coverage
    return {
        "runs": len(starts),
        "trips_total": coverage["trips_total"],
        "verified": coverage["trips_verified"],
        "warming_up": coverage["trips_warming"],
        "no_data": coverage["trips_total"] - coverage["trips_with_fares"],
        "deals": sum(1 for trip in result.trips.values() if trip.status == "VERIFIED" and is_deal_tier(trip.tier)),
        "export": export,
    }
