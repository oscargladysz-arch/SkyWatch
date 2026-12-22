"""Run telemetry: request counts, searches, freshness, provider health and the health rules (ARCHITECTURE.md §6.2,
§15).

One `TelemetryRecorder` lives for one run. The provider hands it one `LookupRecord` per request (`record_lookup`).
`run_ingestion` then reports the provider status, the end of the search loop, the notes, the stage counts and the
freshness block; the engine adds its stage counts. `finalize` appends the run record to the runs of the previous
document and returns the telemetry document of §6.2, which `data/telemetry.json` and the bundle
`web/public/data/telemetry.json` hold unchanged.

Latencies are int milliseconds with nearest-rank percentiles, all zero when there is no sample. Every rounding is
half-up in exact decimal arithmetic (§9.4). Counts in reasons use `skywatch.words.plural`, so a count of 1 takes
the singular form (§15).
"""

from __future__ import annotations

import copy
import logging
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from .config import Settings
from .history.statefile import check_data_dir
from .jsonio import read_json, write_json
from .models import BundleMode, HealthStatus, LookupRecord, ProviderStatus, RunMode, StopReason
from .timeutil import due_from, ensure_utc, iso_utc, parse_iso
from .words import plural

log = logging.getLogger(__name__)

SCHEMA_VERSION = 2
COVERAGE_KEYS: tuple[str, ...] = (
    "nations_total",
    "live",
    "warming_up",
    "no_data",
    "gateway_mapped",
    "cities_total",
    "trips_total",
    "trips_with_fares",
    "trips_verified",
    "trips_warming",
)
OUTCOME_KEYS: tuple[str, ...] = ("attempted", "found", "empty", "invalid", "errors")
COUNTING_STATUSES: frozenset[str] = frozenset({"ok", "blocked", "disabled"})  # §11.1
MAX_NOTES = 40
MAX_NOTE_CHARS = 300
MIN_JUDGED_LOOKUPS = 10  # the health rules about the outcomes of searches need this many (§15)

_GATE_PROVIDER = "kiwi"  # its status decides whether a run counts for the cadence gate (§11.1)
_OUTCOME_KEY = {"found": "found", "empty": "empty", "invalid": "invalid", "error": "errors"}
_ANSWERED = frozenset({"found", "empty"})


# ---- numbers -------------------------------------------------------------------------------------


def _round_half_up(value: float, ndigits: int = 0) -> float:
    """Round half away from zero to `ndigits` decimals in exact decimal arithmetic (4.95 -> 5.0 with 1 decimal)."""
    return float(Decimal(repr(float(value))).quantize(Decimal(1).scaleb(-ndigits), rounding=ROUND_HALF_UP))


def _round_int(value: float) -> int:
    return int(_round_half_up(value))


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def latency_stats(samples: Sequence[float]) -> dict[str, int]:
    """LatencyStats in int ms: n, average, nearest-rank p50 and p95, maximum; all zero without a sample."""
    vals = sorted(float(s) for s in samples if s is not None and math.isfinite(float(s)) and float(s) >= 0)
    n = len(vals)
    if n == 0:
        return {"n": 0, "avg": 0, "p50": 0, "p95": 0, "max": 0}

    def nearest_rank(p: int) -> float:
        rank = max(1, -(-p * n // 100))  # ceil(p / 100 * n) in integer arithmetic
        return vals[rank - 1]

    return {
        "n": n,
        "avg": _round_int(sum(vals) / n),
        "p50": _round_int(nearest_rank(50)),
        "p95": _round_int(nearest_rank(95)),
        "max": _round_int(vals[-1]),
    }


def _clip(text: str, limit: int = MAX_NOTE_CHARS) -> str:
    """`text` on one line with single spaces, cut to `limit` characters, the last three being "..." when cut."""
    s = " ".join(str(text).split())
    return s if len(s) <= limit else s[: limit - 3] + "..."


def bundle_mode_for(mode: RunMode) -> BundleMode:
    """The mode of a run's state files and bundles: a dry run reads the live state, so it is live."""
    return "live" if mode in ("live", "dry_run") else mode  # type: ignore[return-value]


# ---- the cadence gate ----------------------------------------------------------------------------


def last_counting_start(doc: Mapping[str, Any] | None) -> datetime | None:
    """§11.1: the newest `started_at` among the live runs of `doc` whose provider status is ok, blocked or
    disabled.

    None when `doc` is None, is not a live document of schema 2, or has no such run. Never raises.
    """
    if not isinstance(doc, Mapping) or doc.get("schema_version") != SCHEMA_VERSION or doc.get("mode") != "live":
        return None
    runs = doc.get("runs")
    if not isinstance(runs, list):
        return None
    newest: datetime | None = None
    for run in runs:
        started = _counting_start(run)
        if started is not None and (newest is None or started > newest):
            newest = started
    return newest


def _counting_start(run: Any) -> datetime | None:
    """The start of `run` when it counts for the gate, else None."""
    if not isinstance(run, Mapping) or run.get("mode") != "live":
        return None
    by_provider = run.get("by_provider")
    entry = by_provider.get(_GATE_PROVIDER) if isinstance(by_provider, Mapping) else None
    status = entry.get("status") if isinstance(entry, Mapping) else None
    started = run.get("started_at")
    if not isinstance(status, str) or status not in COUNTING_STATUSES or not isinstance(started, str):
        return None
    try:
        return parse_iso(started)
    except (ValueError, OverflowError):
        return None


# ---- the recorder --------------------------------------------------------------------------------


@dataclass(slots=True)
class _Bucket:
    """Request counts and latency samples of one slice of the run: all requests, or those of one provider."""

    total: int = 0
    ok: int = 0
    errors: int = 0
    http_429: int = 0
    answered: int = 0  # searches that ended found or empty
    samples: list[float] = field(default_factory=list)

    def add(self, http_status: int | None, latency_ms: float) -> None:
        self.total += 1
        if http_status is not None and 200 <= http_status < 300:
            self.ok += 1
        else:
            self.errors += 1
        if http_status == 429:
            self.http_429 += 1
        self.samples.append(float(latency_ms))

    def counts(self) -> dict[str, int]:
        return {"total": self.total, "ok": self.ok, "errors": self.errors, "http_429": self.http_429}


class TelemetryRecorder:
    """Collects the telemetry of one run and renders the telemetry document (§6.2) in `finalize`."""

    def __init__(
        self,
        settings: Settings,
        *,
        previous: dict[str, Any] | None,
        started_at: datetime,
        mode: RunMode,
    ) -> None:
        self.settings = settings
        self.mode: RunMode = mode
        self.started_at = ensure_utc(started_at).replace(microsecond=0)
        self._all = _Bucket()
        self._buckets: dict[str, _Bucket] = {}
        self._statuses: dict[str, ProviderStatus] = {}  # the providers of the run, in the order they were reported
        self._errors: dict[str, str | None] = {}
        self._crashed: dict[str, bool] = {}
        self._outcomes: dict[str, int] = dict.fromkeys(OUTCOME_KEYS, 0)
        self._follow_ups = 0
        self._answer_ms: list[float] = []
        self._stop_reason: StopReason | None = None
        self._loop_seconds = 0.0
        self._trips_checked = 0
        self._trips_priced = 0
        self._freshness: dict[str, Any] | None = None
        self._stages: dict[str, dict[str, int | bool]] = {}
        self._notes: list[str] = []
        self._failed: str | None = None

        prev = self._accept_previous(previous)
        runs = prev.get("runs") if prev is not None else None
        self._previous_runs: list[dict[str, Any]] = (
            [r for r in runs if isinstance(r, dict)] if isinstance(runs, list) else []
        )
        providers = prev.get("providers") if prev is not None else None
        self._previous_providers: Mapping[str, Any] = providers if isinstance(providers, Mapping) else {}
        freshness = prev.get("freshness") if prev is not None else None
        self._previous_freshness: dict[str, Any] | None = (
            copy.deepcopy(freshness) if isinstance(freshness, dict) else None
        )

    @property
    def bundle_mode(self) -> BundleMode:
        """live, mock or demo: the mode of this run's state files and bundles."""
        return bundle_mode_for(self.mode)

    def _accept_previous(self, previous: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
        if previous is None:
            return None
        if previous.get("schema_version") != SCHEMA_VERSION or previous.get("mode") != self.bundle_mode:
            log.warning(
                "telemetry: previous document ignored; a %s run reads only schema %d documents of mode %r",
                self.mode,
                SCHEMA_VERSION,
                self.bundle_mode,
            )
            return None
        return previous

    # ---- recording ---------------------------------------------------------------------------------

    def record_lookup(self, record: LookupRecord) -> None:
        """Count one request in the request counts and the latency. A request with an outcome is a search and counts
        in the lookup counts as well; the ones that open a session or end on a hard stop have none."""
        self._all.add(record.http_status, record.latency_ms)
        bucket = self._buckets.setdefault(record.provider, _Bucket())
        bucket.add(record.http_status, record.latency_ms)
        if record.outcome is None:
            return
        self._outcomes["attempted"] += 1
        self._outcomes[_OUTCOME_KEY[record.outcome]] += 1
        self._follow_ups += record.follow_up
        if record.outcome in _ANSWERED:
            self._answer_ms.append(float(record.latency_ms))
            bucket.answered += 1

    def set_provider_status(
        self, provider: str, status: ProviderStatus, *, error: str | None = None, crashed: bool | None = None
    ) -> None:
        """Report a provider of the run with its status and this run's error text (None for a run that went well).

        `crashed` says that an exception ended the provider. Such a run is DEGRADED also when searches were answered
        before it (§15). A later call for the same provider replaces all three; without `crashed` it keeps the flag.
        """
        self._buckets.setdefault(provider, _Bucket())
        self._statuses[provider] = status
        self._errors[provider] = None if error is None else _clip(error)
        self._crashed[provider] = self._crashed.get(provider, False) if crashed is None else crashed

    def set_lookup_run(
        self, *, stop_reason: StopReason | None, loop_seconds: float, trips_checked: int, trips_priced: int
    ) -> None:
        """Report how the search loop ended, the seconds from the first request to the last answer, the trips that
        got their answer, and those of them that have a price."""
        self._stop_reason = stop_reason
        self._loop_seconds = _round_half_up(max(0.0, float(loop_seconds)), 1)
        self._trips_checked = int(trips_checked)
        self._trips_priced = int(trips_priced)

    def set_freshness(self, freshness: Mapping[str, Any]) -> None:
        """Report the freshness block this run computed after its search loop."""
        self._freshness = copy.deepcopy(dict(freshness))

    def add_stage(self, stage: str, **counts: int | bool) -> None:
        """Add counts to a stage: ints accumulate, bools overwrite."""
        bucket = self._stages.setdefault(stage, {})
        for key, value in counts.items():
            if isinstance(value, bool):
                bucket[key] = value
            else:
                bucket[key] = int(bucket.get(key, 0)) + int(value)

    def note(self, message: str) -> None:
        """Add a note to the run, on one line and cut to MAX_NOTE_CHARS; notes after the first MAX_NOTES are dropped."""
        text = _clip(message)
        if text and len(self._notes) < MAX_NOTES:
            self._notes.append(text)

    def mark_failed(self, error: str) -> None:
        """Make the run's status ERROR. `error` is the reason of row 1 of §15; a later call replaces it."""
        self._failed = _clip(error)

    def provider_status(self, provider: str) -> ProviderStatus | None:
        """The status reported for `provider`, or None while it has not been reported."""
        return self._statuses.get(provider)

    # ---- health (§15) ------------------------------------------------------------------------------

    def _lookup_stats(self) -> dict[str, Any]:
        return {
            **self._outcomes,
            "follow_ups": self._follow_ups,
            "trips_checked": self._trips_checked,
            "trips_priced": self._trips_priced,
            "median_answer_ms": latency_stats(self._answer_ms)["p50"],
            "stop_reason": self._stop_reason,
            "loop_seconds": self._loop_seconds,
        }

    def _health(self) -> tuple[HealthStatus, list[str]]:
        """The reasons of every row of §15 that applies, in table order, and the worst status of those rows.

        The rows about a provider apply once for every reported provider with that status.
        """
        reasons: list[str] = []
        if self._failed is not None:
            reasons.append(self._failed)
        for provider, status in self._statuses.items():
            if status == "blocked":
                requests = plural(self._all.total, "request")
                reasons.append(f"{provider} blocked the run: {self._stop_reason} after {requests}")
        for provider, status in self._statuses.items():
            if status == "error" or self._crashed[provider] or self._stop_reason == "error_streak":
                reasons.append(f"{provider} failed: {self._errors.get(provider)}")
        attempted = self._outcomes["attempted"]
        if attempted >= MIN_JUDGED_LOOKUPS:
            failed = self._outcomes["invalid"] + self._outcomes["errors"]
            if self._outcomes["found"] == 0:
                reasons.append(f"{plural(attempted, 'search', 'searches')} and none found a price")
            if 2 * failed >= attempted:
                reasons.append(f"{failed} of {plural(attempted, 'search', 'searches')} failed")
        status: HealthStatus = "ERROR" if self._failed is not None else ("DEGRADED" if reasons else "HEALTHY")
        return status, reasons

    def interim(self) -> dict[str, Any]:
        """The status, reasons, request counts, latency and lookup counts so far, with §15 applied to them."""
        status, reasons = self._health()
        return {
            "status": status,
            "reasons": reasons,
            "requests": self._all.counts(),
            "latency_ms": latency_stats(self._all.samples),
            "lookups": self._lookup_stats(),
        }

    # ---- the document ------------------------------------------------------------------------------

    def _provider_health(self, provider: str, status: ProviderStatus, finished: datetime) -> dict[str, Any]:
        """`providers[provider]` with the carry-over rules of §6.2."""
        bucket = self._buckets[provider]
        prev = self._previous_providers.get(provider)
        prev = prev if isinstance(prev, Mapping) else {}
        if status == "ok" and bucket.answered > 0:
            last_ok_at = iso_utc(finished)
        else:
            carried = prev.get("last_ok_at")
            last_ok_at = carried if isinstance(carried, str) else None
        error = self._errors.get(provider)
        if bucket.total > 0 or error is not None:
            last_error = error
        else:
            carried = prev.get("last_error")
            last_error = carried if isinstance(carried, str) else None
        return {
            "status": status,
            "last_ok_at": last_ok_at,
            "last_error": last_error,
            "requests": bucket.counts(),
            "latency_ms": latency_stats(bucket.samples),
        }

    def finalize(
        self,
        *,
        finished_at: datetime,
        deals_found: int,
        alerts_sent: int,
        coverage: Mapping[str, int],
        baseline_maturity_pct: float,
    ) -> dict[str, Any]:
        """Append this run's record to the previous runs and return the telemetry document (§6.2).

        Applies §15, keeps the newest `telemetry.max_runs` runs (a run with the same `run_id` replaces the older
        one), computes the schedule over the runs and carries `providers` and `freshness` over by the rules of §6.2.
        """
        finished = ensure_utc(finished_at).replace(microsecond=0)
        run_id = iso_utc(self.started_at)
        status, reasons = self._health()
        cov = {key: _int(coverage.get(key)) for key in COVERAGE_KEYS}
        maturity = _round_half_up(float(baseline_maturity_pct), 1)
        run: dict[str, Any] = {
            "run_id": run_id,
            "started_at": run_id,
            "finished_at": iso_utc(finished),
            "duration_s": _round_half_up(max(0.0, (finished - self.started_at).total_seconds()), 1),
            "mode": self.mode,
            "status": status,
            "reasons": reasons,
            "requests": self._all.counts(),
            "latency_ms": latency_stats(self._all.samples),
            "by_provider": {
                provider: {
                    "status": provider_status,
                    "requests": self._buckets[provider].counts(),
                    "latency_ms": latency_stats(self._buckets[provider].samples),
                }
                for provider, provider_status in self._statuses.items()
            },
            "stages": {stage: dict(counts) for stage, counts in self._stages.items()},
            "lookups": self._lookup_stats(),
            "deals_found": int(deals_found),
            "alerts_sent": int(alerts_sent),
            "coverage": cov,
            "baseline_maturity_pct": maturity,
            "notes": list(self._notes),
        }
        runs = [r for r in self._previous_runs if r.get("run_id") != run_id]
        runs.append(run)
        runs = runs[-self.settings.telemetry.max_runs :]
        schedule = self.settings.schedule
        last = last_counting_start({"schema_version": SCHEMA_VERSION, "mode": self.bundle_mode, "runs": runs})
        due = due_from(last, schedule.cadence_hours, schedule.tolerance_minutes)
        freshness = self._freshness if self._freshness is not None else self._previous_freshness
        return {
            "schema_version": SCHEMA_VERSION,
            "mode": self.bundle_mode,
            "generated_at": iso_utc(finished),
            "health": {"status": status, "reasons": list(reasons)},
            "schedule": {
                "cron": schedule.cron,
                "cadence_hours": schedule.cadence_hours,
                "tolerance_minutes": schedule.tolerance_minutes,
                "last_run_at": run_id,
                "last_counting_run_at": None if last is None else iso_utc(last),
                "due_from": None if due is None else iso_utc(due),
            },
            "current": run,
            "runs": runs,
            "providers": {
                provider: self._provider_health(provider, provider_status, finished)
                for provider, provider_status in self._statuses.items()
            },
            "lookups": run["lookups"],
            "freshness": freshness,
            "coverage": dict(cov),
            "baseline_maturity_pct": maturity,
        }


# ---- the file ------------------------------------------------------------------------------------


def load_telemetry(path: Path | str) -> dict[str, Any] | None:
    """The telemetry document at `path`, or None for a missing, unreadable or non-schema-2 file. Never raises."""
    try:
        doc = read_json(path)
    except (OSError, ValueError, RecursionError) as exc:
        log.warning("telemetry: cannot read %s (%s); starting fresh", path, type(exc).__name__)
        return None
    if not isinstance(doc, dict) or doc.get("schema_version") != SCHEMA_VERSION:
        if doc is not None:
            log.warning("telemetry: %s is not a schema %d telemetry document; starting fresh", path, SCHEMA_VERSION)
        return None
    return doc


def save_telemetry(path: Path | str, doc: Mapping[str, Any]) -> bool:
    """Write the document deterministically, one run per line. Returns True when the file changed.

    Raises StateModeError for a document that is not live in the live tree (the demo-pollution guard of §6.2).
    """
    p = Path(path)
    check_data_dir(p.parent, doc.get("mode"))
    return write_json(p, dict(doc), expand_keys=("runs",))
