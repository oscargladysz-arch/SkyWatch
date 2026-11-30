"""Long-weekend fare filters (ARCHITECTURE.md §5.4). Pure functions, no I/O.

Rules (all driven by ``SearchSettings``):
* Round trip only: a missing return date is rejected as ``one_way``.
* ``strict`` window: ``nights_min <= nights <= nights_max`` (default 3-5). When
  ``enforce_weekday_pattern`` is on, a strict-length trip must also match the weekday pattern,
  otherwise it is rejected as ``weekday``.
* ``flex`` window (secondary, only when ``flex.enabled``): ``flex.nights_min..nights_max``
  (default 6-7). The weekday pattern is never enforced for flex.
* Any other length is rejected as ``duration``.
* Departure must fall in ``[today + min_lead_days, today + horizon_days]``, else ``dates``.
* ``weekday_match``: departs on a preferred weekday (THU/FRI) AND returns on one (SUN/MON/TUE).
* Cabin: ``trip_class`` (when the provider reports one) must equal ``search.trip_class`` (0 = economy).
* Carriers: only codes listed in ``blocked_carriers`` are rejected (empty by default).
* Stops: unlimited when ``max_stops`` is None; otherwise more stops are rejected.
"""

from __future__ import annotations

from datetime import date, timedelta

from ..config import SearchSettings
from ..models import TripWindow
from ..timeutil import parse_date

# Reject reasons (each is counted as stats["rejected_<reason>"] by the normalizer).
ONE_WAY = "one_way"
DURATION = "duration"
DATES = "dates"
WEEKDAY = "weekday"
CABIN = "cabin"
CARRIER = "carrier"
STOPS = "stops"
PRICE = "price"
ORIGIN = "origin"
UNMONITORED = "unmonitored"
REJECT_REASONS: tuple[str, ...] = (ONE_WAY, DURATION, DATES, WEEKDAY, CABIN, CARRIER, STOPS, PRICE, ORIGIN, UNMONITORED)


def _parse(value: str | None) -> date | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return parse_date(value)  # first 10 chars: the local calendar date as written
    except ValueError:
        return None


def weekday_match(depart: date, ret: date, search: SearchSettings) -> bool:
    return depart.weekday() in search.depart_weekday_idx and ret.weekday() in search.return_weekday_idx


def classify_trip(
    depart_date: str,
    return_date: str | None,
    search: SearchSettings,
    *,
    today: date,
) -> tuple[TripWindow | None, int | None, bool, str | None]:
    """Classify a round trip: ``(window, nights, weekday_match, reject_reason)``.

    Accepted trips have ``window`` set and ``reject_reason`` None; rejected trips the opposite.
    ``nights`` and ``weekday_match`` are filled whenever both dates parse.
    """
    dep = _parse(depart_date)
    if dep is None:
        return None, None, False, DATES
    if not return_date:
        return None, None, False, ONE_WAY
    ret = _parse(return_date)
    if ret is None:
        return None, None, False, DATES
    nights = (ret - dep).days
    match = weekday_match(dep, ret, search)
    if dep < today + timedelta(days=search.min_lead_days) or dep > today + timedelta(days=search.horizon_days):
        return None, nights, match, DATES
    if search.nights_min <= nights <= search.nights_max:
        if search.enforce_weekday_pattern and not match:
            return None, nights, match, WEEKDAY
        return "strict", nights, match, None
    if search.flex.enabled and search.flex.nights_min <= nights <= search.flex.nights_max:
        return "flex", nights, match, None
    return None, nights, match, DURATION


def cabin_ok(trip_class: object, search: SearchSettings) -> bool:
    """True when the provider did not report a cabin or reported the configured one."""
    if trip_class is None or trip_class == "":
        return True
    try:
        return int(trip_class) == int(search.trip_class)
    except (TypeError, ValueError):
        return False


def carrier_blocked(airline: str | None, search: SearchSettings) -> bool:
    return bool(airline) and airline.upper() in search.blocked_carriers  # type: ignore[union-attr]


def stops_exceeded(stops: int | None, search: SearchSettings) -> bool:
    """Unlimited stops unless ``max_stops`` is set; unknown stop counts always pass."""
    return search.max_stops is not None and stops is not None and stops > search.max_stops
