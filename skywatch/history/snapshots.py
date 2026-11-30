"""Current fare per (route, window): fresh replaces, stale expires (ARCHITECTURE.md §6.2, §7.2).

``data/state/snapshots.json`` (one route per line, only routes holding at least one fare)::

    {"mode": "live", "schema_version": 1, "updated_at": "...",
     "routes": {"JFK-BCN": {"strict": Fare.to_dict() | null, "flex": Fare.to_dict() | null}}}

Merge rules, applied per window:
* a fare fetched fresh this run **replaces** the stored fare for that window (even if pricier);
* otherwise the stored fare carries forward while it is younger than ``ttl_hours`` (by
  ``observed_at``) **and** ``depart_date >= today``; else it is dropped.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ..models import BundleMode, Fare, TripWindow
from ..timeutil import ensure_utc, hours_between, parse_iso, today_utc
from .statefile import load_state_doc, save_state_doc

log = logging.getLogger(__name__)

WINDOWS: tuple[TripWindow, ...] = ("strict", "flex")

#: route key -> window -> current fare (a missing window means "no current fare").
Snapshots = dict[str, dict[str, Fare]]


@dataclass(slots=True)
class SnapshotMerge:
    """Result of merging stored snapshots with this run's fresh fares."""

    current: Snapshots = field(default_factory=dict)
    fresh: set[tuple[str, str]] = field(default_factory=set)  # (route key, window) observed this run
    carried: int = 0  # stored fares carried forward
    expired: int = 0  # stored fares dropped (TTL elapsed or departure passed)

    def fare(self, key: str, window: str) -> Fare | None:
        return self.current.get(key, {}).get(window)

    def primary(self, key: str) -> Fare | None:
        """Cheapest current strict fare if any, else the flex fare (§7.2)."""
        windows = self.current.get(key, {})
        return windows.get("strict") or windows.get("flex")

    def is_fresh(self, key: str, window: str) -> bool:
        return (key, window) in self.fresh


def best_fresh_fares(
    fares: Iterable[Fare],
    *,
    valid_keys: set[str] | frozenset[str] | None = None,
    windows: Iterable[str] = WINDOWS,
) -> dict[tuple[str, str], Fare]:
    """Cheapest fresh fare per ``(route key, window)`` (ties: ``Fare.sort_key``)."""
    allowed = set(windows)
    best: dict[tuple[str, str], Fare] = {}
    for fare in fares:
        if fare.window not in allowed:
            continue
        if valid_keys is not None and fare.key not in valid_keys:
            continue
        slot = (fare.key, fare.window)
        held = best.get(slot)
        if held is None or fare.sort_key() < held.sort_key():
            best[slot] = fare
    return best


def is_carry_forward_valid(fare: Fare, *, now: datetime, ttl_hours: float) -> bool:
    """True while the stored fare is younger than ``ttl_hours`` and has not departed yet."""
    try:
        age_hours = hours_between(parse_iso(fare.observed_at), now)
    except (TypeError, ValueError):
        return False
    return age_hours < float(ttl_hours) and fare.depart_date >= today_utc(now)


def merge_snapshots(
    stored: Snapshots,
    fresh: dict[tuple[str, str], Fare],
    *,
    now: datetime,
    ttl_hours: float,
    windows: Iterable[str] = WINDOWS,
) -> SnapshotMerge:
    """Apply the §7.2 rules per window and return the current fares plus freshness flags."""
    now = ensure_utc(now)
    allowed = tuple(w for w in WINDOWS if w in set(windows))
    out = SnapshotMerge()
    keys = set(stored) | {key for key, _ in fresh}
    for key in sorted(keys):
        for window in allowed:
            new = fresh.get((key, window))
            if new is not None:
                out.current.setdefault(key, {})[window] = new
                out.fresh.add((key, window))
                continue
            old = stored.get(key, {}).get(window)
            if old is None:
                continue
            if is_carry_forward_valid(old, now=now, ttl_hours=ttl_hours):
                out.current.setdefault(key, {})[window] = old
                out.carried += 1
            else:
                out.expired += 1
    # Fares stored for windows that are no longer enabled are dropped as expired.
    for key, held in stored.items():
        out.expired += sum(1 for w in held if w not in allowed)
    return out


def snapshots_to_doc(current: Snapshots) -> dict[str, Any]:
    """JSON payload (without the state envelope): only routes with at least one fare."""
    routes: dict[str, Any] = {}
    for key in sorted(current):
        windows = current[key]
        if not any(windows.get(w) for w in WINDOWS):
            continue
        routes[key] = {w: (windows[w].to_dict() if windows.get(w) else None) for w in WINDOWS}
    return {"routes": routes}


def snapshots_from_doc(doc: dict[str, Any] | None) -> Snapshots:
    """Parse a loaded document; malformed fares are skipped with a warning."""
    routes = (doc or {}).get("routes") or {}
    if not isinstance(routes, dict):
        raise ValueError("snapshots 'routes' must be an object")
    out: Snapshots = {}
    skipped = 0
    for key, windows in routes.items():
        if not isinstance(windows, dict):
            skipped += 1
            continue
        for window in WINDOWS:
            raw = windows.get(window)
            if raw is None:
                continue
            try:
                fare = Fare.from_dict(raw)
            except (TypeError, ValueError):
                skipped += 1
                continue
            if fare.window != window or fare.key != key:
                skipped += 1
                continue
            out.setdefault(key, {})[window] = fare
    if skipped:
        log.warning("snapshots: skipped %d malformed fares", skipped)
    return out


def load_snapshots(path: Path | str, *, mode: BundleMode) -> Snapshots:
    """Load ``snapshots.json`` (empty if missing). Enforces the mode guard."""
    return snapshots_from_doc(load_state_doc(path, mode=mode))


def save_snapshots(path: Path | str, current: Snapshots, *, mode: BundleMode, now: datetime) -> bool:
    """Deterministically write current fares (one route per line). Returns True if the file changed."""
    return save_state_doc(path, snapshots_to_doc(current), mode=mode, now=now, expand_keys=("routes",))
