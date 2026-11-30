"""Gap-fill rotation state: ``data/state/scan_state.json`` (ARCHITECTURE.md §5.5, §6.2).

Shape (``routes`` written one entry per line)::

    {"mode": "live", "schema_version": 1, "updated_at": "...Z",
     "routes": {"JFK-BCN": {"last_checked_at": "...Z" | null, "last_found_at": "...Z" | null,
                            "misses": 0, "last_result": "found" | "empty" | "error"}}}

Only Stage-2 (targeted) outcomes are recorded: ``found`` resets ``misses`` and stamps both times;
``empty`` stamps ``last_checked_at`` and increments ``misses``; ``error`` changes neither (the route
stays due). The envelope and the demo-pollution guard (a run refuses a file of another mode) come
from ``skywatch.history.statefile``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ..catalog import Catalog
from ..history.statefile import StateFileError, StateModeError, load_state_doc, save_state_doc
from ..models import BundleMode, RouteCheck, route_key
from ..timeutil import ensure_utc, iso_utc, parse_iso

log = logging.getLogger(__name__)

# Cron start times jitter by minutes, so a route checked at 12:03 must be due again at a run that
# starts at 18:01 when its backoff is 6 h. Without slack the first backoff step would silently
# become 12 h.
BACKOFF_SLACK_HOURS = 0.5
_RESULTS = ("found", "empty", "error")


@dataclass(slots=True)
class RouteScan:
    last_checked_at: str | None = None
    last_found_at: str | None = None
    misses: int = 0
    last_result: RouteCheck | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "last_checked_at": self.last_checked_at,
            "last_found_at": self.last_found_at,
            "last_result": self.last_result,
            "misses": self.misses,
        }

    @classmethod
    def from_dict(cls, d: Any) -> RouteScan:
        if not isinstance(d, dict):
            return cls()
        result = d.get("last_result")
        try:
            misses = max(0, int(d.get("misses") or 0))
        except (TypeError, ValueError):
            misses = 0
        return cls(
            last_checked_at=d.get("last_checked_at") if isinstance(d.get("last_checked_at"), str) else None,
            last_found_at=d.get("last_found_at") if isinstance(d.get("last_found_at"), str) else None,
            misses=misses,
            last_result=result if result in _RESULTS else None,
        )


class ScanState:
    def __init__(self, routes: dict[str, RouteScan] | None = None) -> None:
        self.routes: dict[str, RouteScan] = dict(routes or {})

    # ---- persistence ------------------------------------------------------------------------
    @classmethod
    def load(cls, path: Path, *, mode: BundleMode) -> ScanState:
        """Load the state; a missing or corrupt file gives an empty state. A file of another mode
        raises ``StateModeError`` (demo-pollution guard)."""
        try:
            doc = load_state_doc(path, mode=mode)
        except StateModeError:
            raise
        except StateFileError as exc:
            log.warning("scan_state: %s; starting with an empty rotation state", exc)
            return cls()
        if doc is None:
            return cls()
        raw = doc.get("routes")
        if not isinstance(raw, dict):
            return cls()
        return cls({str(k): RouteScan.from_dict(v) for k, v in raw.items()})

    def save(self, path: Path, *, mode: BundleMode, now: datetime, valid_keys: Iterable[str] | None = None) -> bool:
        """Write the state (routes outside ``valid_keys`` are pruned). Returns True if it changed."""
        keep = set(valid_keys) if valid_keys is not None else None
        routes = {
            k: v.to_dict() for k, v in sorted(self.routes.items()) if keep is None or k in keep
        }
        return save_state_doc(path, {"routes": routes}, mode=mode, now=now, expand_keys=("routes",))

    # ---- bookkeeping ------------------------------------------------------------------------
    def record(self, key: str, result: RouteCheck, now: datetime) -> None:
        scan = self.routes.setdefault(key, RouteScan())
        stamp = iso_utc(now)
        scan.last_result = result
        if result == "found":
            scan.last_checked_at = stamp
            scan.last_found_at = stamp
            scan.misses = 0
        elif result == "empty":
            scan.last_checked_at = stamp
            scan.misses += 1
        # "error": neither last_checked_at nor misses advance, so the route stays due.

    def in_backoff(self, key: str, now: datetime, backoff_hours: Sequence[float]) -> bool:
        """After m >= 1 consecutive empty results a route waits ``backoff_hours[min(m, len) - 1]``."""
        scan = self.routes.get(key)
        if scan is None or scan.misses < 1 or not scan.last_checked_at or not backoff_hours:
            return False
        hours = float(backoff_hours[min(scan.misses, len(backoff_hours)) - 1])
        try:
            checked = parse_iso(scan.last_checked_at)
        except ValueError:
            return False
        return ensure_utc(now) < checked + timedelta(hours=max(0.0, hours - BACKOFF_SLACK_HOURS))

    def gapfill_queue(
        self,
        catalog: Catalog,
        *,
        now: datetime,
        exclude: Iterable[str],
        backoff_hours: Sequence[float],
    ) -> list[str]:
        """§5.5 priority: never-checked routes first by (city rank in nation, nation index, origin
        index), then the rest by oldest ``last_checked_at`` (same tie-break). Routes in ``exclude``
        (strict fare from Stage 1) or in miss-backoff are left out."""
        skip = set(exclude)
        never: list[tuple[tuple[int, int, int], str]] = []
        seen: list[tuple[str, tuple[int, int, int], str]] = []
        for n_idx, nation in enumerate(catalog.nations):
            for c_idx, city in enumerate(nation.cities):
                for o_idx, origin in enumerate(catalog.origins):
                    key = route_key(origin.iata, city.code)
                    if key in skip:
                        continue
                    rank = (c_idx, n_idx, o_idx)
                    scan = self.routes.get(key)
                    if scan is None or not scan.last_checked_at:
                        never.append((rank, key))
                    elif not self.in_backoff(key, now, backoff_hours):
                        seen.append((scan.last_checked_at, rank, key))
        return [k for _, k in sorted(never)] + [k for _, _, k in sorted(seen)]
