"""Run telemetry: request counts, latency percentiles, provider health, SerpApi quota (ARCHITECTURE.md §9.3, §13, §15).

One ``TelemetryRecorder`` lives for one pipeline run. Ingestion records every logical HTTP request
(after retries) through ``record_request``; the CLI calls ``finalize`` once at the end, which returns
the complete ``TelemetryDoc`` (the previous runs plus this one, capped at ``telemetry.max_runs``).
``data/telemetry.json`` and ``web/public/data/telemetry.json`` are that exact document.

Conventions
* Latencies are integer milliseconds; percentiles use the nearest-rank method; all-zero when n = 0.
* ``RequestCounts``: ``total``/``ok``/``errors`` count logical requests, ``http_429`` counts every 429
  response seen (including retried ones) and ``retries`` counts extra attempts.
* ``success_pct = round(100 * ok / total, 1)``, or 0.0 when nothing was requested.
* The SerpApi quota counters live in ``providers.serpapi.quota`` and roll over at the UTC day/month.
* A previous document whose ``mode`` differs from this run's bundle mode is ignored (demo-pollution
  guard); its runs and quota are not carried over.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import Settings
from .jsonio import read_json, write_json
from .models import BundleMode, HealthStatus, ProviderStatus, RunMode
from .paths import DATA_DIR, DEMO_DATA_DIR
from .timeutil import cron_minute, ensure_utc, iso_utc, next_cadence_run

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
PROVIDERS: tuple[str, ...] = ("travelpayouts", "serpapi")
COVERAGE_KEYS: tuple[str, ...] = (
    "nations_total",
    "live",
    "warming_up",
    "no_data",
    "gateway_mapped",
    "cities_total",
    "routes_total",
    "routes_with_fares",
    "routes_verified",
    "routes_warming",
)
AIRPORT_ROUTE_KEYS: tuple[str, ...] = ("routes_tracked", "routes_with_fares", "routes_verified")
# Public stage keys (RunRecord.stages). Other keys passed to add_stage are kept internally only
# (e.g. gapfill "skipped_auth", which feeds the §15 health rules).
STAGE_DEFAULTS: dict[str, dict[str, int | bool]] = {
    "bulk": {"requests": 0, "fares": 0},
    "gapfill": {
        "requests": 0,
        "routes_checked": 0,
        "routes_found": 0,
        "routes_pending": 0,
        "budget_exhausted": False,
    },
    "serpapi": {"requests": 0, "fares": 0},
}
MAX_NOTES = 40
MAX_NOTE_CHARS = 300
_NO_CALL_STATUSES = frozenset({"not_configured", "disabled", "skipped", "quota_exhausted"})


# ------------------------------------------------------------------------------------------------
# Latency statistics
# ------------------------------------------------------------------------------------------------
def _round_int(x: float) -> int:
    """Round half up (deterministic, unlike banker's rounding)."""
    return int(math.floor(x + 0.5))


def latency_stats(samples: Sequence[float]) -> dict[str, int]:
    """``LatencyStats``: {n, avg, p50, p95, max} in int ms (nearest-rank percentiles; zeros if empty)."""
    vals = sorted(float(s) for s in samples if s is not None and math.isfinite(float(s)) and float(s) >= 0)
    n = len(vals)
    if n == 0:
        return {"n": 0, "avg": 0, "p50": 0, "p95": 0, "max": 0}

    def nearest_rank(p: int) -> float:
        rank = max(1, -(-p * n // 100))  # ceil(p/100 * n) in integer arithmetic
        return vals[rank - 1]

    return {
        "n": n,
        "avg": _round_int(sum(vals) / n),
        "p50": _round_int(nearest_rank(50)),
        "p95": _round_int(nearest_rank(95)),
        "max": _round_int(vals[-1]),
    }


@dataclass(slots=True)
class _Bucket:
    """Request counters + latency samples for one slice (all / provider / origin)."""

    total: int = 0
    ok: int = 0
    errors: int = 0
    http_429: int = 0
    retries: int = 0
    samples: list[float] = field(default_factory=list)

    def add(self, *, ok: bool, attempts: int, http_429: int, latency_ms: float | None) -> None:
        self.total += 1
        if ok:
            self.ok += 1
        else:
            self.errors += 1
        self.http_429 += max(0, int(http_429))
        self.retries += max(0, int(attempts) - 1)
        if latency_ms is not None:
            self.samples.append(float(latency_ms))

    def counts(self) -> dict[str, int]:
        return {
            "total": self.total,
            "ok": self.ok,
            "errors": self.errors,
            "http_429": self.http_429,
            "retries": self.retries,
        }

    def success_pct(self) -> float:
        return round(100.0 * self.ok / self.total, 1) if self.total else 0.0


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _clip(text: Any, limit: int = MAX_NOTE_CHARS) -> str:
    s = " ".join(str(text).split())
    return s if len(s) <= limit else s[: limit - 3] + "..."


def bundle_mode_for(mode: RunMode) -> BundleMode:
    """State/bundle mode of a run mode: a dry run reads live state, so it is ``live``."""
    return "live" if mode in ("live", "dry_run") else mode  # type: ignore[return-value]


# ------------------------------------------------------------------------------------------------
# Recorder
# ------------------------------------------------------------------------------------------------
class TelemetryRecorder:
    """Collects one run's telemetry and renders the ``TelemetryDoc`` (§9.3) in ``finalize``."""

    def __init__(
        self,
        settings: Settings,
        *,
        previous: dict | None,
        started_at: datetime,
        mode: RunMode,
    ) -> None:
        self.settings = settings
        self.mode: RunMode = mode
        self.started_at = ensure_utc(started_at).replace(microsecond=0)
        self._all = _Bucket()
        self._by_provider: dict[str, _Bucket] = {p: _Bucket() for p in PROVIDERS}
        self._by_origin: dict[str, _Bucket] = {o: _Bucket() for o in settings.origins}
        self._origin_fares: dict[str, int] = {o: 0 for o in settings.origins}
        self._provider_status: dict[str, ProviderStatus] = {}
        self._provider_error: dict[str, str] = {}
        self._last_request_error: dict[str, str] = {}
        self._stages: dict[str, dict[str, int | bool]] = {k: dict(v) for k, v in STAGE_DEFAULTS.items()}
        self._notes: list[str] = []
        self._failed: str | None = None

        prev = self._accept_previous(previous)
        self._previous_runs: list[dict[str, Any]] = [
            r for r in (prev or {}).get("runs") or [] if isinstance(r, dict)
        ]
        providers = (prev or {}).get("providers")
        self._previous_providers: dict[str, Any] = providers if isinstance(providers, dict) else {}
        self._quota: dict[str, Any] = self._initial_quota()

    # ---- previous document ------------------------------------------------------------------
    @property
    def bundle_mode(self) -> BundleMode:
        """``live`` / ``mock`` / ``demo``: the mode stamped on this run's state files and bundles."""
        return bundle_mode_for(self.mode)

    def _accept_previous(self, previous: dict | None) -> dict[str, Any] | None:
        if previous is None:
            return None
        if not isinstance(previous, dict) or previous.get("schema_version") != SCHEMA_VERSION:
            self.note("previous telemetry.json ignored (unsupported shape or schema_version)")
            return None
        if previous.get("mode") != self.bundle_mode:
            self.note(
                f"previous telemetry.json has mode={previous.get('mode')!r}; ignored by this "
                f"{self.bundle_mode!r} run (demo-pollution guard)"
            )
            return None
        return previous

    def _initial_quota(self) -> dict[str, Any]:
        serp = self.settings.serpapi
        old: Mapping[str, Any] = {}
        prev_serp = self._previous_providers.get("serpapi")
        if isinstance(prev_serp, Mapping) and isinstance(prev_serp.get("quota"), Mapping):
            old = prev_serp["quota"]
        start_day = self.started_at.date().isoformat()
        quota = {
            "month": str(old.get("month") or start_day[:7]),
            "used_this_month": max(0, _int(old.get("used_this_month"))),
            "monthly_cap": int(serp.monthly_cap),
            "provider_monthly_limit": int(serp.provider_monthly_limit),
            "day": str(old.get("day") or start_day),
            "used_today": max(0, _int(old.get("used_today"))),
            "daily_cap": int(serp.daily_cap),
            "next_origin_index": max(0, _int(old.get("next_origin_index"))),
        }
        n = len(self.settings.origins)
        quota["next_origin_index"] = quota["next_origin_index"] % n if n else 0
        return quota

    # ---- recording ----------------------------------------------------------------------------
    def record_request(
        self,
        *,
        provider: str,
        endpoint: str,
        origin: str | None,
        status_code: int | None,
        latency_ms: float,
        ok: bool,
        attempts: int = 1,
        http_429: int = 0,
        error: str | None = None,
    ) -> None:
        """Record one logical request (``attempts`` = 1 + retries; ``latency_ms`` = time in HTTP)."""
        kwargs = {"ok": bool(ok), "attempts": attempts, "http_429": http_429, "latency_ms": latency_ms}
        self._all.add(**kwargs)
        self._by_provider.setdefault(provider, _Bucket()).add(**kwargs)
        if origin is not None and origin in self._by_origin:
            self._by_origin[origin].add(**kwargs)
        if not ok:
            detail = error or (f"HTTP {status_code}" if status_code else "request failed")
            self._last_request_error[provider] = _clip(f"{endpoint}: {detail}", 200)

    def set_provider_status(self, provider: str, status: ProviderStatus, *, error: str | None = None) -> None:
        self._provider_status[provider] = status
        if error:
            self._provider_error[provider] = _clip(error, 200)

    def add_stage(self, stage: str, **counts: int | bool) -> None:
        """Ints accumulate, bools overwrite."""
        bucket = self._stages.setdefault(stage, {})
        for key, value in counts.items():
            if isinstance(value, bool):
                bucket[key] = value
            else:
                bucket[key] = int(bucket.get(key, 0)) + int(value)

    def add_origin_fares(self, origin: str, n: int) -> None:
        """Fares found for one origin this run (feeds ``by_origin[*].fares_found``)."""
        if origin in self._origin_fares:
            self._origin_fares[origin] += int(n)

    def note(self, message: str) -> None:
        text = _clip(message)
        if text and text not in self._notes and len(self._notes) < MAX_NOTES:
            self._notes.append(text)

    def mark_failed(self, error: str) -> None:
        """Force the run status to ERROR (unhandled failure somewhere in the pipeline)."""
        self._failed = _clip(error, 200)
        self.note(f"run failed: {self._failed}")

    # ---- SerpApi quota guard (§5.7) -----------------------------------------------------------
    def _roll_quota(self, now: datetime) -> None:
        day = ensure_utc(now).date().isoformat()
        if self._quota["month"] != day[:7]:
            self._quota["month"] = day[:7]
            self._quota["used_this_month"] = 0
        if self._quota["day"] != day:
            self._quota["day"] = day
            self._quota["used_today"] = 0

    def serpapi_allowance(self, now: datetime) -> int:
        """SerpApi calls this run may still make: min(per-run, daily left, monthly left), >= 0."""
        self._roll_quota(now)
        serp = self.settings.serpapi
        monthly = min(int(serp.monthly_cap), int(serp.provider_monthly_limit))
        return max(
            0,
            min(
                int(serp.origins_per_run),
                int(serp.daily_cap) - self._quota["used_today"],
                monthly - self._quota["used_this_month"],
            ),
        )

    def consume_serpapi(self, now: datetime, n: int = 1) -> None:
        self._roll_quota(now)
        self._quota["used_today"] += int(n)
        self._quota["used_this_month"] += int(n)

    @property
    def serpapi_next_origin_index(self) -> int:
        return int(self._quota["next_origin_index"])

    @serpapi_next_origin_index.setter
    def serpapi_next_origin_index(self, value: int) -> None:
        n = len(self.settings.origins)
        self._quota["next_origin_index"] = int(value) % n if n else 0

    def serpapi_quota(self) -> dict[str, Any]:
        """Copy of the current ``SerpQuota`` counters."""
        return dict(self._quota)

    # ---- health (§15) -------------------------------------------------------------------------
    def provider_status(self, provider: str) -> ProviderStatus:
        """Explicit status if set, else derived from this run's requests."""
        if provider in self._provider_status:
            return self._provider_status[provider]
        b = self._by_provider.get(provider)
        if b is None or b.total == 0:
            return "skipped"
        if b.errors == 0:
            return "ok"
        return "error" if b.ok == 0 else "degraded"

    def _health(self) -> tuple[HealthStatus, list[str]]:
        h = self.settings.health
        errors: list[str] = []
        degraded: list[str] = []
        tp = self.provider_status("travelpayouts")
        if tp == "not_configured":
            errors.append("TRAVELPAYOUTS_TOKEN not configured")
        elif tp == "error":
            errors.append(f"Travelpayouts error: {self._provider_error.get('travelpayouts') or 'requests failed'}")
        if self._failed:
            errors.append(f"Run failed: {self._failed}")
        if self._all.total:
            pct = self._all.success_pct()
            message = f"{100.0 - pct:.1f}% of requests failed"
            if pct < h.error_below_success_pct:
                errors.append(message)
            elif pct < h.degraded_below_success_pct:
                degraded.append(message)
        if self._all.http_429:
            n = self._all.http_429
            degraded.append(f"{n} HTTP 429 response{'s' if n != 1 else ''}")
        if self.provider_status("serpapi") == "error":
            degraded.append(f"SerpApi error: {self._provider_error.get('serpapi') or 'requests failed'}")
        skipped = int(self._stages.get("gapfill", {}).get("skipped_auth", 0))
        if skipped:
            degraded.append(f"Gap-fill skipped {skipped} routes after an auth failure")
        status: HealthStatus = "ERROR" if errors else ("DEGRADED" if degraded else "HEALTHY")
        return status, errors + degraded

    def interim(self) -> dict:
        """Health so far: {"requests", "latency_ms", "success_pct", "status"} (used in alert footers)."""
        status, _ = self._health()
        return {
            "requests": self._all.counts(),
            "latency_ms": latency_stats(self._all.samples),
            "success_pct": self._all.success_pct(),
            "status": status,
        }

    # ---- finalize -----------------------------------------------------------------------------
    def _public_stages(self) -> dict[str, dict[str, int | bool]]:
        out: dict[str, dict[str, int | bool]] = {}
        for stage, defaults in STAGE_DEFAULTS.items():
            have = self._stages.get(stage, {})
            out[stage] = {
                k: (bool(have.get(k, v)) if isinstance(v, bool) else int(have.get(k, v))) for k, v in defaults.items()
            }
        return out

    def _provider_health(self, provider: str, finished: datetime) -> dict[str, Any]:
        b = self._by_provider.get(provider) or _Bucket()
        prev = self._previous_providers.get(provider)
        prev = prev if isinstance(prev, Mapping) else {}
        last_ok_at = iso_utc(finished) if b.ok else prev.get("last_ok_at")
        if b.total or provider in self._provider_error:
            last_error = self._provider_error.get(provider) or (
                self._last_request_error.get(provider) if b.errors else None
            )
        else:
            last_error = prev.get("last_error")
        return {
            "status": self.provider_status(provider),
            "last_ok_at": last_ok_at,
            "last_error": last_error,
            "requests": b.counts(),
            "latency_ms": latency_stats(b.samples),
        }

    def _airport_health(self, origin: str, airport_routes: Mapping[str, Mapping[str, int]]) -> dict[str, Any]:
        h = self.settings.health
        b = self._by_origin.get(origin) or _Bucket()
        status: HealthStatus
        if b.total:
            pct = b.success_pct()
            status = (
                "ERROR"
                if pct < h.error_below_success_pct
                else ("DEGRADED" if pct < h.degraded_below_success_pct else "HEALTHY")
            )
        else:  # no requests for this airport: only unhealthy if the primary provider is down
            status = "ERROR" if self.provider_status("travelpayouts") in ("not_configured", "error") else "HEALTHY"
        lat = latency_stats(b.samples)
        routes = airport_routes.get(origin) or {}
        return {
            "status": status,
            "routes_tracked": _int(routes.get("routes_tracked")),
            "routes_with_fares": _int(routes.get("routes_with_fares")),
            "routes_verified": _int(routes.get("routes_verified")),
            "requests": b.total,
            "errors": b.errors,
            "avg_latency_ms": lat["avg"],
            "p95_latency_ms": lat["p95"],
        }

    def finalize(
        self,
        *,
        finished_at: datetime,
        fares_found: int,
        routes_updated: int,
        deals_found: int,
        alerts_sent: int,
        coverage: dict,
        baseline_maturity_pct: float,
        airport_routes: dict[str, dict[str, int]],
    ) -> dict:
        """Render the complete ``TelemetryDoc`` (previous runs + this run, capped at max_runs)."""
        finished = ensure_utc(finished_at).replace(microsecond=0)
        self._roll_quota(finished)
        status, reasons = self._health()
        cov = {k: _int((coverage or {}).get(k)) for k in COVERAGE_KEYS}
        maturity = round(float(baseline_maturity_pct or 0.0), 1)
        run_id = iso_utc(self.started_at)
        providers = list(PROVIDERS) + sorted(p for p in self._by_provider if p not in PROVIDERS)
        run: dict[str, Any] = {
            "run_id": run_id,
            "started_at": run_id,
            "finished_at": iso_utc(finished),
            "duration_s": round(max(0.0, (finished - self.started_at).total_seconds()), 1),
            "mode": self.mode,
            "status": status,
            "reasons": reasons,
            "requests": self._all.counts(),
            "success_pct": self._all.success_pct(),
            "latency_ms": latency_stats(self._all.samples),
            "by_provider": {
                p: {
                    "status": self.provider_status(p),
                    "requests": self._by_provider[p].counts(),
                    "latency_ms": latency_stats(self._by_provider[p].samples),
                }
                for p in providers
            },
            "by_origin": {
                o: {
                    "requests": self._by_origin[o].counts(),
                    "latency_ms": latency_stats(self._by_origin[o].samples),
                    "fares_found": self._origin_fares[o],
                }
                for o in self.settings.origins
            },
            "stages": self._public_stages(),
            "fares_found": _int(fares_found),
            "routes_updated": _int(routes_updated),
            "deals_found": _int(deals_found),
            "alerts_sent": _int(alerts_sent),
            "coverage": cov,
            "baseline_maturity_pct": maturity,
            "notes": list(self._notes),
        }
        history = [r for r in self._previous_runs if r.get("run_id") != run_id]
        runs = (history + [run])[-max(1, int(self.settings.telemetry.max_runs)) :]
        cadence = int(self.settings.schedule.cadence_hours)
        return {
            "schema_version": SCHEMA_VERSION,
            "mode": self.bundle_mode,
            "generated_at": iso_utc(finished),
            "health": {"status": status, "reasons": list(reasons)},
            "schedule": {
                "cron": self.settings.schedule.cron,
                "cadence_hours": cadence,
                "last_run_at": run_id,
                "next_run_at": iso_utc(next_cadence_run(self.started_at, cadence, cron_minute(self.settings.schedule.cron))),
            },
            "current": run,
            "runs": runs,
            "providers": {
                "travelpayouts": self._provider_health("travelpayouts", finished),
                "serpapi": {**self._provider_health("serpapi", finished), "quota": self.serpapi_quota()},
            },
            "airports": {o: self._airport_health(o, airport_routes or {}) for o in self.settings.origins},
            "coverage": cov,
            "baseline_maturity_pct": maturity,
        }


# ------------------------------------------------------------------------------------------------
# Persistence
# ------------------------------------------------------------------------------------------------
def _in_live_tree(path: Path) -> bool:
    p = path.resolve()
    return p.is_relative_to(DATA_DIR.resolve()) and not p.is_relative_to(DEMO_DATA_DIR.resolve())


def load_telemetry(path: Path) -> dict | None:
    """Previous ``TelemetryDoc`` or None (missing, unreadable or not schema v1). Never raises."""
    try:
        doc = read_json(path)
    except (OSError, ValueError) as exc:
        log.warning("telemetry: cannot read %s (%s); starting fresh", path, type(exc).__name__)
        return None
    if not isinstance(doc, dict) or doc.get("schema_version") != SCHEMA_VERSION:
        if doc is not None:
            log.warning("telemetry: %s has an unsupported shape; starting fresh", path)
        return None
    return doc


def save_telemetry(path: Path, doc: dict) -> bool:
    """Write the doc deterministically (one run per line). Returns True if the file changed.

    Refuses to write a non-live document into the live ``data/`` tree (demo-pollution guard).
    """
    p = Path(path)
    if doc.get("mode") != "live" and _in_live_tree(p):
        raise ValueError(f"refusing to write {doc.get('mode')!r} telemetry into the live data dir ({p})")
    return write_json(p, doc, expand_keys=("runs",))
