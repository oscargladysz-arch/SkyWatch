"""Alert dedup ledger ``data/alerts_sent.json`` (ARCHITECTURE.md §6.2, §8).

Shape (one entry per line, sorted by ``(sent_at, route)``)::

    {"mode": "live", "schema_version": 1, "updated_at": "...",
     "entries": [{"route", "depart_date", "return_date", "price_usd", "median", "drop_pct",
                  "sent_at", "channels": ["telegram", ...]}]}

Cooldown rule: a deal is suppressed when the same key (scope ``route``: the route; scope
``route_dates``: route + depart + return) alerted less than ``cooldown_hours`` ago, **unless** the
new price is at least ``rearm_drop_pct`` % below the most recent alerted price for that key.
Entries are pruned after ``ledger_retention_days``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..config import AlertSettings
from ..history.statefile import load_state_doc, save_state_doc
from ..models import BundleMode
from ..timeutil import ensure_utc, hours_between, iso_utc, parse_iso

if TYPE_CHECKING:
    from ..engine import ScoredRoute

log = logging.getLogger(__name__)

COOLDOWN_SCOPES = ("route", "route_dates")


@dataclass(frozen=True, slots=True)
class LedgerEntry:
    """One delivered alert."""

    route: str
    depart_date: str
    return_date: str
    price_usd: int
    median: float | None
    drop_pct: float | None
    sent_at: str  # ISO UTC
    channels: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "route": self.route,
            "depart_date": self.depart_date,
            "return_date": self.return_date,
            "price_usd": self.price_usd,
            "median": self.median,
            "drop_pct": self.drop_pct,
            "sent_at": self.sent_at,
            "channels": list(self.channels),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> LedgerEntry:
        return cls(
            route=str(d["route"]),
            depart_date=str(d.get("depart_date") or ""),
            return_date=str(d.get("return_date") or ""),
            price_usd=int(d["price_usd"]),
            median=None if d.get("median") is None else float(d["median"]),
            drop_pct=None if d.get("drop_pct") is None else float(d["drop_pct"]),
            sent_at=iso_utc(parse_iso(str(d["sent_at"]))),
            channels=tuple(str(c) for c in d.get("channels") or ()),
        )

    def sort_key(self) -> tuple[str, str, str, str]:
        return (self.sent_at, self.route, self.depart_date, self.return_date)


def _matches(entry: LedgerEntry, route: str, depart_date: str, return_date: str, scope: str) -> bool:
    if entry.route != route:
        return False
    if scope == "route_dates":
        return entry.depart_date == depart_date and entry.return_date == return_date
    return True


class AlertLedger:
    """In-memory alert ledger with cooldown / re-arm logic."""

    def __init__(self, entries: Iterable[LedgerEntry] = ()) -> None:
        self.entries: list[LedgerEntry] = sorted(entries, key=LedgerEntry.sort_key)

    def __len__(self) -> int:
        return len(self.entries)

    def last_alert(
        self,
        route: str,
        *,
        depart_date: str,
        return_date: str,
        now: datetime,
        cooldown_hours: float,
        scope: str = "route",
    ) -> LedgerEntry | None:
        """Most recent matching entry sent less than ``cooldown_hours`` before ``now`` (or None)."""
        if scope not in COOLDOWN_SCOPES:
            raise ValueError(f"cooldown_scope must be one of {COOLDOWN_SCOPES}, got {scope!r}")
        latest: LedgerEntry | None = None
        for entry in self.entries:
            if not _matches(entry, route, depart_date, return_date, scope):
                continue
            if hours_between(parse_iso(entry.sent_at), now) >= float(cooldown_hours):
                continue
            if latest is None or entry.sent_at >= latest.sent_at:
                latest = entry
        return latest

    def should_alert(
        self,
        route: str,
        *,
        depart_date: str,
        return_date: str,
        price_usd: int,
        now: datetime,
        alerts: AlertSettings,
    ) -> bool:
        """False while in cooldown, unless ``price <= last_price * (1 - rearm_drop_pct / 100)``."""
        last = self.last_alert(
            route,
            depart_date=depart_date,
            return_date=return_date,
            now=now,
            cooldown_hours=alerts.cooldown_hours,
            scope=alerts.cooldown_scope,
        )
        if last is None:
            return True
        threshold = Decimal(last.price_usd) * (Decimal(100) - Decimal(repr(float(alerts.rearm_drop_pct))))
        return Decimal(int(price_usd)) * 100 <= threshold

    def record(self, entries: Iterable[LedgerEntry]) -> None:
        self.entries = sorted([*self.entries, *entries], key=LedgerEntry.sort_key)

    def prune(self, now: datetime, retention_days: float) -> int:
        """Drop entries older than ``retention_days``; returns how many were removed."""
        keep = [e for e in self.entries if hours_between(parse_iso(e.sent_at), now) < float(retention_days) * 24]
        removed = len(self.entries) - len(keep)
        self.entries = keep
        return removed

    def to_doc(self) -> dict[str, Any]:
        return {"entries": [e.to_dict() for e in self.entries]}

    @classmethod
    def from_doc(cls, doc: dict[str, Any] | None) -> AlertLedger:
        entries: list[LedgerEntry] = []
        skipped = 0
        for raw in (doc or {}).get("entries") or []:
            try:
                entries.append(LedgerEntry.from_dict(raw))
            except (KeyError, TypeError, ValueError):
                skipped += 1
        if skipped:
            log.warning("alert ledger: skipped %d malformed entries", skipped)
        return cls(entries)


def entries_for_deals(deals: Sequence[ScoredRoute], *, now: datetime, channels: Sequence[str]) -> list[LedgerEntry]:
    """Ledger entries for deals delivered at ``now`` through ``channels``."""
    sent_at = iso_utc(ensure_utc(now))
    out: list[LedgerEntry] = []
    for d in deals:
        if d.fare is None:
            continue
        out.append(
            LedgerEntry(
                route=d.key,
                depart_date=d.fare.depart_date,
                return_date=d.fare.return_date,
                price_usd=d.fare.price_usd,
                median=None if d.baseline is None else d.baseline.get("median"),
                drop_pct=d.drop_pct,
                sent_at=sent_at,
                channels=tuple(sorted(channels)),
            )
        )
    return out


def load_ledger(path: Path | str, *, mode: BundleMode) -> AlertLedger:
    """Load ``alerts_sent.json`` (empty ledger if missing). Enforces the mode guard."""
    return AlertLedger.from_doc(load_state_doc(path, mode=mode))


def save_ledger(path: Path | str, ledger: AlertLedger, *, mode: BundleMode, now: datetime) -> bool:
    """Deterministically write the ledger (one entry per line). Returns True if the file changed."""
    return save_state_doc(path, ledger.to_doc(), mode=mode, now=now, expand_keys=("entries",))
