"""The alert ledger ``alerts_sent.json``: the deals that were sent, for the cooldown (ARCHITECTURE.md §6.2, §8).

The file holds one entry per deal that at least one channel sent, keyed by trip and written one per line::

    {"schema_version": 2, "mode": "live", "updated_at": "2027-01-20T16:17:12Z",
     "entries": [{"trip": "REK:long_weekend", "depart_date": "2027-06-03", "return_date": "2027-06-06",
                  "price_usd": 338, "median": 458.0, "drop_pct": 26.2, "sent_at": "2027-01-20T16:17:12Z",
                  "channels": ["telegram"]}]}

Entries are sorted by ``(sent_at, trip, depart_date, return_date)`` and pruned after ``ledger_retention_days``. The
cooldown reads the trip, the dates, the price and ``sent_at``; ``median``, ``drop_pct`` and ``channels`` are kept for
the owner, and no code reads them.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..config import AlertSettings
from ..history.statefile import load_state_doc, save_state_doc
from ..models import BundleMode
from ..timeutil import hours_between, iso_utc, parse_iso
from ..words import plural

if TYPE_CHECKING:
    from ..engine import ScoredTrip

log = logging.getLogger(__name__)

COOLDOWN_SCOPES: tuple[str, ...] = ("route", "route_dates")


def _text(d: Mapping[str, Any], name: str) -> str:
    value = d[name]
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a non-empty string, got {value!r}")
    return value


def _day(d: Mapping[str, Any], name: str) -> str:
    return date.fromisoformat(_text(d, name)).isoformat()


def _int(d: Mapping[str, Any], name: str) -> int:
    value = d[name]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer, got {value!r}")
    return value


def _number(d: Mapping[str, Any], name: str) -> float:
    value = d[name]
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{name} must be a number, got {value!r}")
    return float(value)


def _channels(d: Mapping[str, Any]) -> tuple[str, ...]:
    value = d["channels"]
    if not isinstance(value, list | tuple) or not all(isinstance(name, str) for name in value):
        raise ValueError(f"channels must be a list of channel names, got {value!r}")
    return tuple(sorted(value))


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    """One deal that at least one channel sent."""

    trip: str  # trip key
    depart_date: str
    return_date: str
    price_usd: int
    median: float  # the usual price the alert named
    drop_pct: float
    sent_at: str  # ISO UTC: the start of the run that sent it
    channels: tuple[str, ...]  # sorted names of the channels that reported sent

    def to_dict(self) -> dict[str, Any]:
        return {
            "trip": self.trip,
            "depart_date": self.depart_date,
            "return_date": self.return_date,
            "price_usd": self.price_usd,
            "median": self.median,
            "drop_pct": self.drop_pct,
            "sent_at": self.sent_at,
            "channels": list(self.channels),
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> LedgerEntry:
        """The entry of one ledger line; raises KeyError for a missing field and ValueError for a bad value."""
        if not isinstance(d, Mapping):
            raise ValueError(f"a ledger entry must be an object, got {d!r}")
        return cls(
            trip=_text(d, "trip"),
            depart_date=_day(d, "depart_date"),
            return_date=_day(d, "return_date"),
            price_usd=_int(d, "price_usd"),
            median=_number(d, "median"),
            drop_pct=_number(d, "drop_pct"),
            sent_at=iso_utc(parse_iso(_text(d, "sent_at"))),
            channels=_channels(d),
        )

    def sort_key(self) -> tuple[str, str, str, str]:
        return (self.sent_at, self.trip, self.depart_date, self.return_date)


class AlertLedger:
    """The sent deals in memory, sorted by ``LedgerEntry.sort_key``, with the cooldown of §8."""

    def __init__(self, entries: Iterable[LedgerEntry] = ()) -> None:
        self._entries: list[LedgerEntry] = sorted(entries, key=LedgerEntry.sort_key)

    def __len__(self) -> int:
        return len(self._entries)

    def last_alert(self, trip: str, *, depart_date: str, return_date: str, scope: str) -> LedgerEntry | None:
        """The newest entry of this trip (scope ``route``) or of this trip and these dates (``route_dates``).

        Raises ValueError for any other scope.
        """
        if scope not in COOLDOWN_SCOPES:
            raise ValueError(f"cooldown scope must be one of {', '.join(COOLDOWN_SCOPES)}, got {scope!r}")
        newest: LedgerEntry | None = None
        for entry in self._entries:  # sorted by sent_at, so the last match is the newest
            if entry.trip != trip:
                continue
            if scope == "route" or (entry.depart_date == depart_date and entry.return_date == return_date):
                newest = entry
        return newest

    def should_alert(
        self,
        trip: str,
        *,
        depart_date: str,
        return_date: str,
        price_usd: int,
        now: datetime,
        alerts: AlertSettings,
    ) -> bool:
        """False while the newest entry of the scope is younger than ``cooldown_hours``, unless the price re-arms.

        The price re-arms when ``price_usd <= last price × (1 − rearm_drop_pct / 100)``, compared in exact decimal
        arithmetic with ``rearm_drop_pct`` as written in the settings.
        """
        last = self.last_alert(trip, depart_date=depart_date, return_date=return_date, scope=alerts.cooldown_scope)
        if last is None or hours_between(parse_iso(last.sent_at), now) >= float(alerts.cooldown_hours):
            return True
        threshold = Decimal(last.price_usd) * (Decimal(100) - Decimal(str(alerts.rearm_drop_pct)))
        return Decimal(price_usd) * 100 <= threshold

    def record(self, entries: Iterable[LedgerEntry]) -> None:
        self._entries = sorted([*self._entries, *entries], key=LedgerEntry.sort_key)

    def prune(self, now: datetime, retention_days: float) -> int:
        """Drop the entries sent ``retention_days`` days or longer before ``now``; returns how many it dropped."""
        hours = float(retention_days) * 24
        kept = [entry for entry in self._entries if hours_between(parse_iso(entry.sent_at), now) < hours]
        dropped = len(self._entries) - len(kept)
        self._entries = kept
        return dropped

    def to_doc(self) -> dict[str, Any]:
        return {"entries": [entry.to_dict() for entry in self._entries]}

    @classmethod
    def from_doc(cls, doc: Mapping[str, Any] | None) -> AlertLedger:
        """The ledger of a loaded document. Entries that cannot be read are left out with a warning."""
        raw = (doc or {}).get("entries")
        if raw is None:
            return cls()
        if not isinstance(raw, list):
            log.warning("alert ledger: entries is not a list; the ledger starts empty")
            return cls()
        entries: list[LedgerEntry] = []
        for item in raw:
            try:
                entries.append(LedgerEntry.from_dict(item))
            except (KeyError, ValueError):
                continue
        left_out = len(raw) - len(entries)
        if left_out:
            log.warning("alert ledger: left out %s that cannot be read", plural(left_out, "entry", "entries"))
        return cls(entries)


def entries_for_deals(deals: Sequence[ScoredTrip], *, now: datetime, channels: Sequence[str]) -> list[LedgerEntry]:
    """One entry per deal, sent at the run's ``now`` through ``channels``; none without a channel that sent."""
    if not channels:
        return []
    sent_at = iso_utc(now)
    names = tuple(sorted(channels))
    entries: list[LedgerEntry] = []
    for deal in deals:
        fare, baseline, drop = deal.fare, deal.baseline, deal.drop_pct
        if fare is None or baseline is None or drop is None:
            log.warning("alert ledger: %s is not a deal and gets no entry", deal.key)
            continue
        entries.append(
            LedgerEntry(
                trip=deal.key,
                depart_date=fare.depart_date,
                return_date=fare.return_date,
                price_usd=fare.price_usd,
                median=float(baseline["median"]),
                drop_pct=drop,
                sent_at=sent_at,
                channels=names,
            )
        )
    return entries


def load_ledger(path: Path | str, *, mode: BundleMode) -> AlertLedger:
    """The ledger in ``path``, empty when the file is missing.

    Raises StateModeError for a file of another mode and StateFileError for a file that is not a schema 2 state file.
    """
    return AlertLedger.from_doc(load_state_doc(path, mode=mode))


def save_ledger(path: Path | str, ledger: AlertLedger, *, mode: BundleMode, now: datetime) -> bool:
    """Write the ledger, one entry per line; returns True when the file changed."""
    return save_state_doc(path, ledger.to_doc(), mode=mode, now=now, expand_keys=("entries",))
