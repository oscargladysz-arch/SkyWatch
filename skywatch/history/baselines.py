"""The daily samples of every trip's current fare and their prior-day stats (ARCHITECTURE.md §6.2, §7.1).

``history/trip_baselines.json`` (one trip per line)::

    {"mode": "live", "schema_version": 2, "updated_at": "...", "window_days": 180,
     "trips": {"REK:long_weekend": {"query": "3f2a9c01b7de", "series": {"2026-12-22": 461, ...},
                                    "stats": {"median", "p25", "min", "max", "sample_days"}}}}

Rules:
* ``series[day] = min(existing, price)`` for the trip's fresh current fare: one sample per trip and UTC day.
* A series belongs to one query of the trip (``Trip.query``). With another query the trip starts a new one, so
  prices found under different rules are never compared.
* The engine computes its stats over prior days only (``day < today``) on every run. The stored ``stats``
  cover the whole series and are written for people who read the file; the loader ignores them.
* Series keep the most recent ``window_days`` days (today included). Trips without samples and trips that
  are not in the trip universe are dropped.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..models import BundleMode
from ..scoring import baseline_stats
from .statefile import StateFileError, load_state_doc, save_state_doc

if TYPE_CHECKING:
    from ..trips import Trip

log = logging.getLogger(__name__)

_DEFAULT_WINDOW_DAYS = 180
_QUERY = re.compile(r"[0-9a-f]{12}")


def _valid_day(value: Any) -> bool:
    try:
        return isinstance(value, str) and len(value) == 10 and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _valid_price(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


class BaselineStore:
    """In-memory view of ``trip_baselines.json``: per trip key its query and ``{day: lowest price}``."""

    def __init__(self, window_days: int = _DEFAULT_WINDOW_DAYS) -> None:
        if window_days < 1:
            raise ValueError("window_days must be >= 1")
        self.window_days = int(window_days)
        self._trips: dict[str, tuple[str, dict[str, int]]] = {}

    @classmethod
    def from_doc(cls, doc: Mapping[str, Any] | None, *, window_days: int = _DEFAULT_WINDOW_DAYS) -> BaselineStore:
        """The store of a loaded document; the stored stats and window are ignored.

        Raises StateFileError when ``trips`` is not an object; a malformed trip or sample is skipped.
        """
        store = cls(window_days)
        trips = (doc or {}).get("trips", {})
        if not isinstance(trips, Mapping):
            raise StateFileError("baselines 'trips' must be an object")
        dropped = 0
        for key, block in trips.items():
            block = block if isinstance(block, Mapping) else {}
            query, series = block.get("query"), block.get("series")
            if not isinstance(query, str) or not _QUERY.fullmatch(query) or not isinstance(series, Mapping):
                dropped += 1
                continue
            samples = {day: price for day, price in series.items() if _valid_day(day) and _valid_price(price)}
            dropped += len(series) - len(samples)
            if samples:
                store._trips[key] = (query, samples)
        if dropped:
            log.warning("baselines: ignored %d malformed entries", dropped)
        return store

    def trip_keys(self) -> list[str]:
        """The trips with at least one sample, sorted."""
        return sorted(self._trips)

    def series(self, trip: Trip) -> dict[str, int]:
        """A copy of the trip's ``{day: lowest price}`` series in day order; empty without one of its query."""
        query, samples = self._trips.get(trip.key, ("", {}))
        return {day: samples[day] for day in sorted(samples)} if query == trip.query else {}

    def prior_values(self, trip: Trip, today: str) -> list[int]:
        """The samples of the days before ``today`` (YYYY-MM-DD), in day order."""
        return [price for day, price in self.series(trip).items() if day < today]

    def stats(self, trip: Trip, today: str) -> dict[str, Any] | None:
        """BaselineStats of the prior days, or None when there is no prior day."""
        return baseline_stats(self.prior_values(trip, today))

    def sample_days(self, trip: Trip, today: str) -> int:
        """The number of prior days with a sample."""
        return len(self.prior_values(trip, today))

    def observe(self, trip: Trip, day: str, price: int) -> bool:
        """Add a fresh sample: ``series[day] = min(existing, price)``. True when the series changed.

        A series of another query is dropped first.
        """
        if not _valid_day(day):
            raise ValueError(f"day must be YYYY-MM-DD, got {day!r}")
        if not _valid_price(price):
            raise ValueError(f"price must be a positive whole number, got {price!r}")
        query, samples = self._trips.get(trip.key, (trip.query, {}))
        if query != trip.query:
            samples = {}
        current = samples.get(day)
        if current is not None and current <= price:
            return False
        samples[day] = price
        self._trips[trip.key] = (trip.query, samples)
        return True

    def trim(self, today: str, universe: Sequence[Trip]) -> int:
        """Keep the last ``window_days`` days (``today`` included) of the trips of the universe; drop every other
        trip and every series of another query.

        Returns the number of samples removed.
        """
        cutoff = (date.fromisoformat(today) - timedelta(days=self.window_days - 1)).isoformat()
        queries = {trip.key: trip.query for trip in universe}
        removed = 0
        for key, (query, samples) in list(self._trips.items()):
            old = list(samples) if queries.get(key) != query else [day for day in samples if day < cutoff]
            for day in old:
                del samples[day]
            removed += len(old)
            if not samples:
                del self._trips[key]
        return removed

    def to_doc(self) -> dict[str, Any]:
        """The payload of the file, without the state envelope; stats cover the whole series."""
        trips = {
            key: {
                "query": query,
                "series": {day: samples[day] for day in sorted(samples)},
                "stats": baseline_stats(list(samples.values())),
            }
            for key, (query, samples) in sorted(self._trips.items())
        }
        return {"trips": trips, "window_days": self.window_days}


def load_baselines(path: Path | str, *, mode: BundleMode, window_days: int = _DEFAULT_WINDOW_DAYS) -> BaselineStore:
    """The store in ``path``, empty when the file is missing. Raises StateModeError and StateFileError."""
    doc = load_state_doc(path, mode=mode)
    try:
        return BaselineStore.from_doc(doc, window_days=window_days)
    except StateFileError as exc:
        raise StateFileError(f"{Path(path)}: {exc}") from exc


def save_baselines(path: Path | str, store: BaselineStore, *, mode: BundleMode, now: datetime) -> bool:
    """Write the store, one trip per line. True when the file changed; raises StateModeError."""
    return save_state_doc(path, store.to_doc(), mode=mode, now=now, expand_keys=("trips",))
