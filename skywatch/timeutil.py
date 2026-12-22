"""Time helpers. All timestamps are timezone-aware UTC; serialized as 'YYYY-MM-DDTHH:MM:SSZ'."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


def utcnow() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def iso_utc(dt: datetime) -> str:
    """2026-11-29T18:00:07Z (second precision)."""
    return ensure_utc(dt).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str) -> datetime:
    """Parse ISO-8601 ('Z' or offset; naive => UTC) into an aware UTC datetime."""
    v = value.strip()
    if v.endswith("Z") or v.endswith("z"):
        v = v[:-1] + "+00:00"
    return ensure_utc(datetime.fromisoformat(v))


def today_utc(now: datetime) -> str:
    """Observation day for history series = UTC calendar date of the run (ARCHITECTURE.md §7.1)."""
    return ensure_utc(now).date().isoformat()


def hours_between(earlier: datetime, later: datetime) -> float:
    return (ensure_utc(later) - ensure_utc(earlier)).total_seconds() / 3600.0


def due_from(last_start: datetime | None, cadence_hours: int, tolerance_minutes: int) -> datetime | None:
    """When the cadence gate opens again (§11.1): `last_start`, the start of the newest run that counts, plus
    `cadence_hours`, minus `tolerance_minutes`, in UTC. None when `last_start` is None, which means due now."""
    if last_start is None:
        return None
    return ensure_utc(last_start) + timedelta(hours=cadence_hours) - timedelta(minutes=tolerance_minutes)
