"""Long-weekend filter rules (ARCHITECTURE.md §5.4): skywatch.ingest.filters."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest

from skywatch.config import FlexSettings, SearchSettings, load_settings
from skywatch.ingest.filters import cabin_ok, carrier_blocked, classify_trip, stops_exceeded

TODAY = date(2026, 11, 29)  # a Sunday
THU = date(2027, 1, 14)  # a Thursday


@pytest.fixture(scope="module")
def search() -> SearchSettings:
    s = load_settings().search
    # The committed defaults are what the user asked for; the tests below rely on them.
    assert (s.nights_min, s.nights_max, s.flex.enabled, s.flex.nights_min, s.flex.nights_max) == (3, 5, True, 6, 7)
    assert s.max_stops is None and s.blocked_carriers == () and s.trip_class == 0
    assert (s.horizon_days, s.min_lead_days, s.enforce_weekday_pattern) == (365, 1, False)
    return s


def trip(depart: date, nights: int) -> tuple[str, str]:
    return depart.isoformat(), (depart + timedelta(days=nights)).isoformat()


@pytest.mark.parametrize(
    ("nights", "window", "reason"),
    [
        (0, None, "duration"),
        (1, None, "duration"),
        (2, None, "duration"),
        (3, "strict", None),
        (4, "strict", None),
        (5, "strict", None),
        (6, "flex", None),
        (7, "flex", None),
        (8, None, "duration"),
        (14, None, "duration"),
    ],
)
def test_night_windows(search: SearchSettings, nights: int, window: str | None, reason: str | None) -> None:
    got_window, got_nights, _, got_reason = classify_trip(*trip(THU, nights), search, today=TODAY)
    assert (got_window, got_nights, got_reason) == (window, nights, reason)


def test_flex_disabled_rejects_six_and_seven(search: SearchSettings) -> None:
    no_flex = replace(search, flex=FlexSettings(enabled=False, nights_min=6, nights_max=7))
    for nights in (6, 7):
        assert classify_trip(*trip(THU, nights), no_flex, today=TODAY)[3] == "duration"
    assert classify_trip(*trip(THU, 4), no_flex, today=TODAY)[0] == "strict"


def test_negative_stay_is_rejected(search: SearchSettings) -> None:
    window, nights, _, reason = classify_trip("2027-01-18", "2027-01-14", search, today=TODAY)
    assert (window, nights, reason) == (None, -4, "duration")


def test_one_way_is_rejected(search: SearchSettings) -> None:
    assert classify_trip(THU.isoformat(), None, search, today=TODAY) == (None, None, False, "one_way")
    assert classify_trip(THU.isoformat(), "", search, today=TODAY)[3] == "one_way"


def test_unparseable_dates_are_rejected(search: SearchSettings) -> None:
    assert classify_trip("soon", "2027-01-18", search, today=TODAY)[3] == "dates"
    assert classify_trip("2027-01-14", "2027-13-40", search, today=TODAY)[3] == "dates"


def test_full_iso_datetimes_use_the_local_calendar_date(search: SearchSettings) -> None:
    window, nights, match, reason = classify_trip(
        "2027-01-14T23:55:00-05:00", "2027-01-18T00:10:00+09:00", search, today=TODAY
    )
    assert (window, nights, match, reason) == ("strict", 4, True, None)


def test_lead_and_horizon_bounds(search: SearchSettings) -> None:
    def reason(depart: date) -> str | None:
        return classify_trip(*trip(depart, 4), search, today=TODAY)[3]

    assert reason(TODAY) == "dates"  # before today + min_lead_days (1)
    assert reason(TODAY - timedelta(days=3)) == "dates"
    assert reason(TODAY + timedelta(days=1)) is None
    assert reason(TODAY + timedelta(days=365)) is None  # rolling 12-month horizon, inclusive
    assert reason(TODAY + timedelta(days=366)) == "dates"
    longer_lead = replace(search, min_lead_days=7)
    assert classify_trip(*trip(TODAY + timedelta(days=6), 4), longer_lead, today=TODAY)[3] == "dates"
    assert classify_trip(*trip(TODAY + timedelta(days=7), 4), longer_lead, today=TODAY)[3] is None


@pytest.mark.parametrize(
    ("depart", "nights", "expected"),
    [
        (date(2027, 1, 14), 4, True),  # Thu -> Mon
        (date(2027, 1, 14), 3, True),  # Thu -> Sun
        (date(2027, 1, 15), 4, True),  # Fri -> Tue
        (date(2027, 1, 15), 5, False),  # Fri -> Wed
        (date(2027, 1, 12), 4, False),  # Tue -> Sat
        (date(2027, 1, 16), 3, False),  # Sat -> Tue (depart day not preferred)
    ],
)
def test_weekday_match_flag(search: SearchSettings, depart: date, nights: int, expected: bool) -> None:
    window, _, match, reason = classify_trip(*trip(depart, nights), search, today=TODAY)
    assert match is expected
    assert (window, reason) == ("strict", None)  # a preference only, unless enforced


def test_enforced_weekday_pattern(search: SearchSettings) -> None:
    enforced = replace(search, enforce_weekday_pattern=True)
    assert classify_trip(*trip(date(2027, 1, 14), 4), enforced, today=TODAY)[0] == "strict"
    window, nights, match, reason = classify_trip(*trip(date(2027, 1, 12), 4), enforced, today=TODAY)
    assert (window, nights, match, reason) == (None, 4, False, "weekday")
    # The weekday pattern is never enforced for the secondary flex window.
    assert classify_trip(*trip(date(2027, 1, 12), 7), enforced, today=TODAY)[0] == "flex"


def test_cabin_must_be_economy(search: SearchSettings) -> None:
    assert cabin_ok(None, search) and cabin_ok(0, search) and cabin_ok("0", search)
    assert not cabin_ok(1, search) and not cabin_ok(2, search) and not cabin_ok("business", search)


def test_all_airlines_allowed_unless_blocked(search: SearchSettings) -> None:
    assert not carrier_blocked("NK", search)
    assert not carrier_blocked(None, search)
    blocked = replace(search, blocked_carriers=("NK", "F9"))
    assert carrier_blocked("NK", blocked) and carrier_blocked("f9", blocked)
    assert not carrier_blocked("DL", blocked) and not carrier_blocked(None, blocked)


def test_unlimited_stops_by_default(search: SearchSettings) -> None:
    assert not stops_exceeded(5, search)
    capped = replace(search, max_stops=1)
    assert not stops_exceeded(0, capped) and not stops_exceeded(1, capped)
    assert stops_exceeded(2, capped)
    assert not stops_exceeded(None, capped)  # unknown stop counts are not penalised
