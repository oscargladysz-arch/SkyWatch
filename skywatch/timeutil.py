"""Time helpers. All timestamps are timezone-aware UTC; serialized as 'YYYY-MM-DDTHH:MM:SSZ'."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta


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


def parse_date(value: str) -> date:
    """Parse 'YYYY-MM-DD' (also accepts a full ISO datetime and takes its calendar date as written)."""
    return date.fromisoformat(value.strip()[:10])


def day_str(d: date | datetime) -> str:
    if isinstance(d, datetime):
        d = ensure_utc(d).date()
    return d.isoformat()


def today_utc(now: datetime) -> str:
    """Observation day for history series = UTC calendar date of the run (ARCHITECTURE.md §7.1)."""
    return ensure_utc(now).date().isoformat()


def hours_between(earlier: datetime, later: datetime) -> float:
    return (ensure_utc(later) - ensure_utc(earlier)).total_seconds() / 3600.0


def cron_minute(cron: str | None) -> int:
    """Minute field of a five-field cron expression when it is a plain number, else 0."""
    fields = (cron or "").split()
    return int(fields[0]) % 60 if len(fields) == 5 and fields[0].isdigit() else 0


def next_cadence_run(now: datetime, cadence_hours: int = 6, minute: int = 0) -> datetime:
    """Next nominal fire time of cron 'M */N * * *' (N = cadence_hours, M = minute) strictly after
    `now` (UTC). Like cron's */N, the slots restart at 00:M every day."""
    now = ensure_utc(now)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for hour in range(0, 24, max(1, int(cadence_hours))):
        slot = day + timedelta(hours=hour, minutes=minute)
        if slot > now:
            return slot
    return day + timedelta(days=1, minutes=minute)
