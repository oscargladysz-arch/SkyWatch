"""UTC instants, the day of a run and the time arithmetic of the cadence gate (ARCHITECTURE.md §7.1, §11.1).

Every instant is explicit; only the test of `utcnow` reads the clock.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from skywatch.timeutil import (
    due_from,
    ensure_utc,
    hours_between,
    iso_utc,
    parse_iso,
    today_utc,
    utcnow,
)

EASTERN = timezone(timedelta(hours=-5))
TOKYO = timezone(timedelta(hours=9))


def test_due_from_is_cadence_minus_tolerance_after_the_last_start() -> None:
    last = parse_iso("2026-12-08T07:17:42Z")
    assert due_from(last, 6, 30) == parse_iso("2026-12-08T12:47:42Z")
    assert due_from(last, 6, 0) == parse_iso("2026-12-08T13:17:42Z")
    assert due_from(last, 24, 1439) == parse_iso("2026-12-08T07:18:42Z")


def test_due_from_is_none_without_a_run_that_counts() -> None:
    assert due_from(None, 6, 30) is None


@pytest.mark.parametrize("last", [datetime(2026, 12, 8, 7, 17, 42), datetime(2026, 12, 8, 2, 17, 42, tzinfo=EASTERN)])
def test_due_from_is_in_utc_whatever_the_zone_of_the_last_start(last: datetime) -> None:
    result = due_from(last, 6, 30)
    assert result is not None and result.utcoffset() == timedelta(0)
    assert iso_utc(result) == "2026-12-08T12:47:42Z"


@pytest.mark.parametrize(
    ("earlier", "later", "hours"),
    [
        ("2026-12-08T07:17:42Z", "2026-12-08T07:17:42Z", 0.0),
        ("2026-12-08T07:17:42Z", "2026-12-08T13:47:42Z", 6.5),
        ("2026-12-08T07:17:42Z", "2026-12-15T07:17:42Z", 168.0),  # a week
        ("2026-12-08T07:17:42Z", "2026-12-15T07:17:43Z", 604801 / 3600),  # and one second more
        ("2026-12-08T13:47:42Z", "2026-12-08T07:17:42Z", -6.5),
        ("2027-03-14T01:30:00-05:00", "2027-03-14T03:30:00-04:00", 1.0),  # the night the clocks go forward
    ],
)
def test_hours_between_counts_real_hours(earlier: str, later: str, hours: float) -> None:
    start, end = datetime.fromisoformat(earlier), datetime.fromisoformat(later)
    assert hours_between(start, end) == pytest.approx(hours, abs=1e-9)


def test_hours_between_counts_a_time_without_a_zone_as_utc() -> None:
    assert hours_between(datetime(2026, 12, 8, 7), datetime(2026, 12, 8, 7, tzinfo=EASTERN)) == 5.0


@pytest.mark.parametrize(
    "text",
    [
        "2026-12-08T07:17:42Z",
        "2026-12-08T07:17:42z",
        " 2026-12-08T07:17:42Z\n",
        "2026-12-08T07:17:42",  # without a zone it is UTC
        "2026-12-08T02:17:42-05:00",
        "2026-12-08T16:17:42+09:00",
    ],
)
def test_parse_iso_gives_the_instant_in_utc(text: str) -> None:
    result = parse_iso(text)
    assert result == datetime(2026, 12, 8, 7, 17, 42, tzinfo=UTC) and result.utcoffset() == timedelta(0)


def test_iso_utc_writes_whole_seconds_in_utc() -> None:
    assert iso_utc(datetime(2026, 12, 8, 2, 17, 42, 999999, tzinfo=EASTERN)) == "2026-12-08T07:17:42Z"
    assert iso_utc(datetime(2026, 12, 8, 7, 17, 42)) == "2026-12-08T07:17:42Z"
    assert ensure_utc(datetime(2026, 12, 8, 2, 17, tzinfo=EASTERN)).utcoffset() == timedelta(0)


def test_utcnow_is_the_running_second_in_utc() -> None:
    before = datetime.now(UTC)
    now = utcnow()
    assert now.utcoffset() == timedelta(0) and now.microsecond == 0
    assert before - timedelta(seconds=1) < now <= datetime.now(UTC)


def test_the_day_of_a_run_is_the_utc_day_of_its_start() -> None:
    evening = datetime(2026, 12, 7, 23, 59, tzinfo=EASTERN)
    assert today_utc(evening) == "2026-12-08"
    morning = datetime(2026, 12, 8, 8, 59, tzinfo=TOKYO)
    assert today_utc(morning) == "2026-12-07"
    assert today_utc(datetime(2026, 12, 8, 0, 0)) == "2026-12-08"
