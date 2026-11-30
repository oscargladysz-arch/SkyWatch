"""Rolling daily-lowest price series per (route, window) and prior-day stats (ARCHITECTURE.md §6.2, §7.1).

``data/history/route_baselines.json`` (one route per line)::

    {"mode": "live", "schema_version": 1, "updated_at": "...", "window_days": 180,
     "routes": {"JFK-BCN": {"strict": {"series": {"2026-11-28": 512, ...},
                                       "stats": {"median", "p25", "min", "max", "sample_days", "as_of"} | null},
                            "flex": {...}}}}

Rules:
* ``series[day] = min(existing, cheapest fresh price)``: one observation per UTC day, per window.
  Only fares fetched fresh this run are observed; carried-forward fares never add observations.
* Stats use **prior days only** (``date < today``) and are recomputed on every run.
* Series are trimmed to the most recent ``window_days`` days (today included).
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from ..models import BundleMode, TripWindow
from ..scoring import baseline_stats
from ..timeutil import today_utc
from .statefile import load_state_doc, save_state_doc

log = logging.getLogger(__name__)

WINDOWS: tuple[TripWindow, ...] = ("strict", "flex")
DEFAULT_WINDOW_DAYS = 180


def _valid_day(value: str) -> bool:
    try:
        return len(value) == 10 and date.fromisoformat(value).isoformat() == value
    except (TypeError, ValueError):
        return False


class BaselineStore:
    """In-memory view of ``route_baselines.json``: ``key -> window -> {day: lowest price}``."""

    def __init__(self, window_days: int = DEFAULT_WINDOW_DAYS) -> None:
        if window_days < 1:
            raise ValueError("window_days must be >= 1")
        self.window_days = int(window_days)
        self._routes: dict[str, dict[str, dict[str, int]]] = {}

    # ---- construction ----------------------------------------------------------------------
    @classmethod
    def from_doc(cls, doc: dict[str, Any] | None, *, window_days: int = DEFAULT_WINDOW_DAYS) -> BaselineStore:
        """Rebuild a store from a loaded document (stored stats are ignored and recomputed)."""
        store = cls(window_days)
        routes = (doc or {}).get("routes") or {}
        if not isinstance(routes, dict):
            raise ValueError("baselines 'routes' must be an object")
        dropped = 0
        for key, windows in routes.items():
            if not isinstance(windows, dict):
                dropped += 1
                continue
            for window in WINDOWS:
                block = windows.get(window)
                if not isinstance(block, dict):
                    continue
                for day, price in (block.get("series") or {}).items():
                    if _valid_day(day) and isinstance(price, int | float) and not isinstance(price, bool) and price > 0:
                        store._routes.setdefault(key, {}).setdefault(window, {})[day] = int(price)
                    else:
                        dropped += 1
        if dropped:
            log.warning("baselines: ignored %d malformed entries", dropped)
        return store

    # ---- queries ---------------------------------------------------------------------------
    def route_keys(self) -> list[str]:
        return sorted(self._routes)

    def __contains__(self, key: object) -> bool:
        return key in self._routes

    def series(self, key: str, window: str) -> dict[str, int]:
        """Copy of the ``{day: lowest price}`` series, in date order (empty if unknown)."""
        raw = self._routes.get(key, {}).get(window, {})
        return {d: raw[d] for d in sorted(raw)}

    def prior_values(self, key: str, window: str, today: str) -> list[int]:
        """Daily lowest prices strictly before ``today`` (YYYY-MM-DD)."""
        raw = self._routes.get(key, {}).get(window, {})
        return [v for d, v in raw.items() if d < today]

    def stats(self, key: str, window: str, today: str) -> dict[str, Any] | None:
        """Prior-day BaselineStats (median, p25, min, max, sample_days) or None if no prior day."""
        return baseline_stats(self.prior_values(key, window, today))

    def sample_days(self, key: str, window: str, today: str) -> int:
        """Number of distinct prior days observed for this route/window."""
        return len(self.prior_values(key, window, today))

    # ---- mutation --------------------------------------------------------------------------
    def observe(self, key: str, window: str, day: str, price: int) -> bool:
        """Record a fresh observation: ``series[day] = min(existing, price)``. True if it changed."""
        if window not in WINDOWS:
            raise ValueError(f"unknown window {window!r}")
        if not _valid_day(day):
            raise ValueError(f"day must be YYYY-MM-DD, got {day!r}")
        price = int(price)
        if price <= 0:
            raise ValueError("price must be positive")
        series = self._routes.setdefault(key, {}).setdefault(window, {})
        current = series.get(day)
        if current is not None and current <= price:
            return False
        series[day] = price
        return True

    def set_series(self, key: str, window: str, series: dict[str, int]) -> None:
        """Replace a whole series (used by demo seeding and tests)."""
        if window not in WINDOWS:
            raise ValueError(f"unknown window {window!r}")
        clean = {d: int(v) for d, v in series.items() if _valid_day(d) and int(v) > 0}
        if clean:
            self._routes.setdefault(key, {})[window] = clean
        else:
            self._routes.get(key, {}).pop(window, None)
            if key in self._routes and not self._routes[key]:
                del self._routes[key]

    def trim(self, today: str) -> int:
        """Keep only the last ``window_days`` days (``today`` included); drop empty series/routes.

        Returns the number of removed day entries.
        """
        cutoff = (date.fromisoformat(today) - timedelta(days=self.window_days - 1)).isoformat()
        removed = 0
        for key in list(self._routes):
            windows = self._routes[key]
            for window in list(windows):
                series = windows[window]
                old = [d for d in series if d < cutoff]
                for d in old:
                    del series[d]
                removed += len(old)
                if not series:
                    del windows[window]
            if not windows:
                del self._routes[key]
        return removed

    # ---- serialization ---------------------------------------------------------------------
    def to_doc(self, today: str) -> dict[str, Any]:
        """JSON payload (without the state envelope); stats are prior-day stats as of ``today``."""
        routes: dict[str, Any] = {}
        for key in sorted(self._routes):
            block: dict[str, Any] = {}
            for window in WINDOWS:
                series = self._routes[key].get(window)
                if not series:
                    continue
                stats = self.stats(key, window, today)
                block[window] = {
                    "series": {d: series[d] for d in sorted(series)},
                    "stats": None if stats is None else {**stats, "as_of": today},
                }
            if block:
                routes[key] = block
        return {"routes": routes, "window_days": self.window_days}


def load_baselines(
    path: Path | str, *, mode: BundleMode, window_days: int = DEFAULT_WINDOW_DAYS
) -> BaselineStore:
    """Load ``route_baselines.json`` (empty store if missing). Enforces the mode guard."""
    doc = load_state_doc(path, mode=mode)
    return BaselineStore.from_doc(doc, window_days=window_days)


def save_baselines(path: Path | str, store: BaselineStore, *, mode: BundleMode, now: datetime) -> bool:
    """Deterministically write the store (one route per line). Returns True if the file changed."""
    return save_state_doc(path, store.to_doc(today_utc(now)), mode=mode, now=now, expand_keys=("routes",))
