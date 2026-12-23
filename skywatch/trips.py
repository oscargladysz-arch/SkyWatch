"""Calendar, trip rules, slots, options, eligibility, the trip universe, what an offer must fulfil, and labels
(ARCHITECTURE.md §5.1, §5.2).

All dates of a trip run from home to home: it starts on the local day of the first take-off at a home airport and
ends on the local day of the last landing at one.

Pure: imports the standard library, skywatch.geo and skywatch.models only. The Catalog and Settings
types are imported for annotations only, so skywatch.config can import this module.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Literal

from .geo import haversine_km
from .models import TRIP_TYPES, Offer, TripType, trip_key

if TYPE_CHECKING:
    from .catalog import Catalog, City, Origin
    from .config import Settings

WEEKDAY_NAMES: tuple[str, ...] = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")  # index == date.weekday()
ID_PATTERN: re.Pattern[str] = re.compile(r"^[a-z0-9-]+$")

_NOTE_MAX_CHARS = 300
_BREAK_TYPES: tuple[TripType, ...] = ("break_8", "break_11")
_DATE_TEXT = re.compile(r"\d{4}-\d{2}-\d{2}")
_CALENDAR_KEYS = ("name", "note", "class_weekdays", "terms", "breaks", "blackouts")
_WINDOW_KEYS = ("id", "name", "first_day", "last_day")
_LONG_WEEKEND_KEYS = ("enabled", "depart_weekday", "nights", "max_travel_minutes", "return_slack_minutes", "last_day")
_BREAK_KEYS = ("enabled", "days_min", "days_max", "max_travel_minutes", "return_slack_minutes")


# ---- calendar and trip rules ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Window:
    """A term, a break or a blackout. Both days are inclusive."""

    id: str
    name: str
    first_day: date
    last_day: date

    @property
    def days(self) -> int:
        return (self.last_day - self.first_day).days + 1


def _calendar_order(window: Window) -> tuple[date, str]:
    return (window.first_day, window.id)


@dataclass(frozen=True, slots=True)
class Calendar:
    """The owner's calendar (§3). Terms, breaks and blackouts are kept sorted by (first_day, id)."""

    name: str
    breaks: tuple[Window, ...] = ()
    blackouts: tuple[Window, ...] = ()
    note: str | None = None  # the owner's remark, shown under the breaks (§10.8)
    terms: tuple[Window, ...] = ()  # the weeks with classes
    class_weekdays: tuple[int, ...] = tuple(range(7))  # date.weekday() of the days with classes in a term

    def __post_init__(self) -> None:
        for name in ("breaks", "blackouts", "terms"):
            object.__setattr__(self, name, tuple(sorted(getattr(self, name), key=_calendar_order)))

    def break_window(self, break_id: str) -> Window:
        """The break with this id; KeyError when there is none."""
        for window in self.breaks:
            if window.id == break_id:
                return window
        raise KeyError(break_id)

    def is_class_day(self, day: date) -> bool:
        """True on the class weekdays of a term, except in a break after its first day: classes end on the day a break
        begins."""
        if day.weekday() not in self.class_weekdays or any(b.first_day < day <= b.last_day for b in self.breaks):
            return False
        return any(term.first_day <= day <= term.last_day for term in self.terms)

    def touches_blackout(self, first: date, last: date) -> bool:
        """True when any day of [first, last] lies in a blackout."""
        return any(b.first_day <= last and first <= b.last_day for b in self.blackouts)


@dataclass(frozen=True, slots=True)
class LongWeekendRule:
    enabled: bool = True
    depart_weekday: int = 3  # date.weekday(); "THU" in the YAML
    nights: int = 3
    max_travel_minutes: int | None = 360
    return_slack_minutes: int | None = None  # None: that of TripRules
    last_day: date | None = None  # every long weekend is back home by this day; None: there is no last one


@dataclass(frozen=True, slots=True)
class BreakRule:
    enabled: bool
    days_min: int
    days_max: int
    max_travel_minutes: int | None
    return_slack_minutes: int | None = None  # None: that of TripRules


@dataclass(frozen=True, slots=True)
class TripRules:
    return_slack_minutes: int = 45
    first_day_from_hour: int = 0  # no take-off before this local hour on the first day of a long weekend or a break
    class_day_from_hour: tuple[tuple[str, int], ...] = ()  # the home airports with another hour when that is a class day
    long_weekend: LongWeekendRule = field(default_factory=LongWeekendRule)
    break_8: BreakRule = field(default_factory=lambda: BreakRule(True, 8, 10, 600))
    break_11: BreakRule = field(default_factory=lambda: BreakRule(True, 11, 21, 1440, return_slack_minutes=0))

    def enabled(self, trip_type: TripType) -> bool:
        return _rule(self, trip_type).enabled

    def class_day_hour(self, origin: str) -> int:
        """The local hour from which a trip may take off at this home airport on a class day."""
        return dict(self.class_day_from_hour).get(origin, self.first_day_from_hour)

    def limit_out(self, trip_type: TripType) -> int | None:
        """The travel-time limit of the outbound direction, in minutes; None means no limit."""
        return _rule(self, trip_type).max_travel_minutes

    def limit_back(self, trip_type: TripType) -> int | None:
        """The outbound limit plus the slack of the trip type, or else the general one; None means no limit."""
        rule = _rule(self, trip_type)
        slack = self.return_slack_minutes if rule.return_slack_minutes is None else rule.return_slack_minutes
        return None if rule.max_travel_minutes is None else rule.max_travel_minutes + slack


def _rule(rules: TripRules, trip_type: TripType) -> LongWeekendRule | BreakRule:
    if trip_type not in TRIP_TYPES:
        raise ValueError(f"unknown trip type {trip_type!r}")
    rule: LongWeekendRule | BreakRule = getattr(rules, trip_type)
    return rule


def _break_rule(rules: TripRules, trip_type: TripType) -> BreakRule:
    rule = _rule(rules, trip_type)
    if not isinstance(rule, BreakRule):
        raise ValueError(f"{trip_type} is not a break trip type")
    return rule


# ---- parsing (ValueError names the key; skywatch.config wraps it in ConfigError) ------------------


def _mapping(value: Any, key: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError(f"{key} must be a mapping")
    return value


def _reject_unknown(raw: Mapping[str, Any], allowed: Sequence[str], key: str) -> None:
    for name in raw:
        if name not in allowed:
            raise ValueError(f"unknown key {key}.{name}")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _int(value: Any, key: str) -> int:
    if not _is_int(value):
        raise ValueError(f"{key} must be an integer")
    return int(value)


def _bool(value: Any, key: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be true or false")
    return value


def _text(value: Any, key: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string")
    return value


def _day(value: Any, key: str) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, str) and _DATE_TEXT.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise ValueError(f"{key} must be a date written YYYY-MM-DD, not {value!r}")


def _limit(value: Any, key: str) -> int | None:
    if value is None:
        return None
    if not _is_int(value) or value < 1:
        raise ValueError(f"{key} must be null or a positive integer")
    return int(value)


def _hour(value: Any, key: str) -> int:
    hour = _int(value, key)
    if not 0 <= hour <= 23:
        raise ValueError(f"{key} must be between 0 and 23")
    return hour


def _class_weekdays(value: Any) -> tuple[int, ...]:
    names = value if isinstance(value, (list, tuple)) else ()
    if not names or any(name not in WEEKDAY_NAMES for name in names) or len(set(names)) != len(names):
        raise ValueError(f"calendar.class_weekdays must be a list with some of {', '.join(WEEKDAY_NAMES)}, each once")
    return tuple(index for index, name in enumerate(WEEKDAY_NAMES) if name in names)


def _class_day_hours(value: Any) -> tuple[tuple[str, int], ...]:
    """The hours by airport code, upper-cased and sorted; skywatch.config checks that they are the home airports."""
    key = "trips.class_day_from_hour"
    hours: dict[str, int] = {}
    for name, hour in _mapping(value, key).items():
        code = name.upper() if isinstance(name, str) else str(name)
        if code in hours:
            raise ValueError(f"{key} names {code} twice")
        hours[code] = _hour(hour, f"{key}.{code}")
    return tuple(sorted(hours.items()))


def _slack(value: Any, key: str) -> int:
    slack = _int(value, key)
    if slack < 0:
        raise ValueError(f"{key} must be at least 0")
    return slack


def _windows(value: Any, key: str) -> list[Window]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{key} must be a list")
    windows: list[Window] = []
    for index, item in enumerate(value):
        where = f"{key}[{index}]"
        if not isinstance(item, Mapping):
            raise ValueError(f"{where} must be a mapping")
        _reject_unknown(item, _WINDOW_KEYS, where)
        for name in _WINDOW_KEYS:
            if name not in item:
                raise ValueError(f"{where}.{name} is required")
        window_id = item["id"]
        if not isinstance(window_id, str) or not ID_PATTERN.fullmatch(window_id):
            raise ValueError(f"{where}.id must match {ID_PATTERN.pattern}")
        if any(w.id == window_id for w in windows):
            raise ValueError(f"{where}.id {window_id} is used twice")
        window = Window(
            id=window_id,
            name=_text(item["name"], f"{where}.name"),
            first_day=_day(item["first_day"], f"{where}.first_day"),
            last_day=_day(item["last_day"], f"{where}.last_day"),
        )
        if window.first_day > window.last_day:
            raise ValueError(f"{where}.first_day is after its last_day")
        windows.append(window)
    return windows


def parse_calendar(raw: Mapping[str, Any]) -> Calendar:
    """Parse and validate the `calendar` section of the settings (§3)."""
    if not isinstance(raw, Mapping):
        raise ValueError("calendar must be a mapping")
    _reject_unknown(raw, _CALENDAR_KEYS, "calendar")
    if "name" not in raw:
        raise ValueError("calendar.name is required")
    name = _text(raw["name"], "calendar.name")
    note = raw.get("note")
    if note is not None and (not isinstance(note, str) or not note.strip() or len(note) > _NOTE_MAX_CHARS):
        raise ValueError(f"calendar.note must be null or a non-empty string of at most {_NOTE_MAX_CHARS} characters")
    terms = _windows(raw.get("terms"), "calendar.terms")
    breaks = _windows(raw.get("breaks"), "calendar.breaks")
    blackouts = _windows(raw.get("blackouts"), "calendar.blackouts")
    ordered = sorted(breaks, key=_calendar_order)
    for earlier, later in zip(ordered, ordered[1:]):
        if later.first_day <= earlier.last_day:
            raise ValueError(f"calendar.breaks {earlier.id} and {later.id} overlap")
    calendar = Calendar(name=name, breaks=tuple(breaks), blackouts=tuple(blackouts), note=note, terms=tuple(terms))
    if "class_weekdays" in raw:
        calendar = replace(calendar, class_weekdays=_class_weekdays(raw["class_weekdays"]))
    return calendar


def _parse_long_weekend(value: Any, default: LongWeekendRule) -> LongWeekendRule:
    key = "trips.long_weekend"
    raw = _mapping(value, key)
    _reject_unknown(raw, _LONG_WEEKEND_KEYS, key)
    values: dict[str, Any] = {}
    if "enabled" in raw:
        values["enabled"] = _bool(raw["enabled"], f"{key}.enabled")
    if "depart_weekday" in raw:
        weekday = raw["depart_weekday"]
        if not isinstance(weekday, str) or weekday not in WEEKDAY_NAMES:
            raise ValueError(f"{key}.depart_weekday must be one of {', '.join(WEEKDAY_NAMES)}")
        values["depart_weekday"] = WEEKDAY_NAMES.index(weekday)
    if "nights" in raw:
        values["nights"] = _int(raw["nights"], f"{key}.nights")
    if "max_travel_minutes" in raw:
        values["max_travel_minutes"] = _limit(raw["max_travel_minutes"], f"{key}.max_travel_minutes")
    if "return_slack_minutes" in raw:
        values["return_slack_minutes"] = _slack(raw["return_slack_minutes"], f"{key}.return_slack_minutes")
    if raw.get("last_day") is not None:
        values["last_day"] = _day(raw["last_day"], f"{key}.last_day")
    rule = replace(default, **values)
    if not 1 <= rule.nights <= 6:
        raise ValueError(f"{key}.nights must be between 1 and 6")
    return rule


def _parse_break(value: Any, default: BreakRule, key: str) -> BreakRule:
    raw = _mapping(value, key)
    _reject_unknown(raw, _BREAK_KEYS, key)
    values: dict[str, Any] = {}
    if "enabled" in raw:
        values["enabled"] = _bool(raw["enabled"], f"{key}.enabled")
    for name in ("days_min", "days_max"):
        if name in raw:
            values[name] = _int(raw[name], f"{key}.{name}")
    if "max_travel_minutes" in raw:
        values["max_travel_minutes"] = _limit(raw["max_travel_minutes"], f"{key}.max_travel_minutes")
    if "return_slack_minutes" in raw:
        values["return_slack_minutes"] = _slack(raw["return_slack_minutes"], f"{key}.return_slack_minutes")
    rule = replace(default, **values)
    if not 1 <= rule.days_min <= rule.days_max:
        raise ValueError(f"{key} needs 1 <= days_min <= days_max")
    return rule


def parse_trip_rules(raw: Mapping[str, Any]) -> TripRules:
    """Parse and validate the `trips` section of the settings (§3).

    A trip-type section that gives only some keys takes the others from the default rule of that type.
    """
    raw = _mapping(raw, "trips")
    _reject_unknown(raw, ("return_slack_minutes", "first_day_from_hour", "class_day_from_hour", *TRIP_TYPES), "trips")
    defaults = TripRules()
    slack = _slack(raw.get("return_slack_minutes", defaults.return_slack_minutes), "trips.return_slack_minutes")
    return TripRules(
        return_slack_minutes=slack,
        first_day_from_hour=_hour(raw.get("first_day_from_hour", defaults.first_day_from_hour), "trips.first_day_from_hour"),
        class_day_from_hour=_class_day_hours(raw.get("class_day_from_hour")),
        long_weekend=_parse_long_weekend(raw.get("long_weekend"), defaults.long_weekend),
        break_8=_parse_break(raw.get("break_8"), defaults.break_8, "trips.break_8"),
        break_11=_parse_break(raw.get("break_11"), defaults.break_11, "trips.break_11"),
    )


# ---- slots and options ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Slot:
    id: str  # "long_weekend", "break_8@spring-2027", ...
    trip_type: TripType
    break_id: str | None
    order: int  # position in slot order among all slots that exist


@dataclass(frozen=True, slots=True)
class TripContext:
    """Everything that decides on one day which trips are looked for and which offers fit them."""

    today: date
    calendar: Calendar
    rules: TripRules
    horizon_days: int
    min_lead_days: int
    home_areas: tuple[tuple[str, ...], ...]  # a trip starts and ends in one of them
    self_transfer: frozenset[str]  # city codes for which a self-transfer is allowed

    @classmethod
    def from_settings(cls, settings: Settings, today: date) -> TripContext:
        return cls(
            today=today,
            calendar=settings.calendar,
            rules=settings.trips,
            horizon_days=settings.search.horizon_days,
            min_lead_days=settings.search.min_lead_days,
            home_areas=settings.home_areas,
            self_transfer=frozenset(settings.kiwi.self_transfer),
        )

    @property
    def first_depart(self) -> date:
        return self.today + timedelta(days=self.min_lead_days)

    @property
    def last_return(self) -> date:
        return self.today + timedelta(days=self.horizon_days)


def _fits(trip_type: TripType, break_id: str | None) -> bool:
    if trip_type == "long_weekend":
        return break_id is None
    return trip_type in _BREAK_TYPES and isinstance(break_id, str) and ID_PATTERN.fullmatch(break_id) is not None


def slot_id(trip_type: TripType, break_id: str | None = None) -> str:
    """'long_weekend' or '{trip_type}@{break_id}'; ValueError when break_id does not fit the type."""
    if not _fits(trip_type, break_id):
        raise ValueError(f"break id {break_id!r} does not fit trip type {trip_type!r}")
    return trip_type if break_id is None else f"{trip_type}@{break_id}"


def parse_slot_id(value: str) -> tuple[TripType, str | None]:
    """(trip type, break id or None) of a slot id; ValueError for any text that slot_id cannot give."""
    name, sep, rest = value.partition("@")
    break_id = rest if sep else None
    for trip_type in TRIP_TYPES:
        if trip_type == name and _fits(trip_type, break_id):
            return trip_type, break_id
    raise ValueError(f"not a slot id: {value!r}")


def _window(slot: Slot, ctx: TripContext) -> Window:
    if slot.break_id is None:
        raise ValueError(f"slot {slot.id} has no break")
    return ctx.calendar.break_window(slot.break_id)


def all_slots(ctx: TripContext) -> list[Slot]:
    """The slots that exist (trip type enabled, break of at least days_min days), in slot order."""
    kinds: list[tuple[TripType, str | None]] = []
    if ctx.rules.long_weekend.enabled:
        kinds.append(("long_weekend", None))
    for window in ctx.calendar.breaks:
        for trip_type in _BREAK_TYPES:
            rule = _break_rule(ctx.rules, trip_type)
            if rule.enabled and window.days >= rule.days_min:
                kinds.append((trip_type, window.id))
    return [Slot(slot_id(t, b), t, b, order) for order, (t, b) in enumerate(kinds)]


def active_slots(ctx: TripContext) -> list[Slot]:
    """The slots of all_slots that have at least one option today."""
    return [slot for slot in all_slots(ctx) if next(_options(slot, ctx), None) is not None]


def is_option(slot: Slot, depart: date, ret: date, ctx: TripContext) -> bool:
    """Whether a trip may leave home on ``depart`` and be back home on ``ret``: the rule of the trip type, the break,
    the blackouts, and the range of days SkyWatch looks at today."""
    if depart < ctx.first_depart or ret > ctx.last_return or ctx.calendar.touches_blackout(depart, ret):
        return False
    if slot.trip_type == "long_weekend":
        lw = ctx.rules.long_weekend
        if lw.last_day is not None and ret > lw.last_day:
            return False
        return depart.weekday() == lw.depart_weekday and ret == depart + timedelta(days=lw.nights)
    window = _window(slot, ctx)
    rule = _break_rule(ctx.rules, slot.trip_type)
    days = (ret - depart).days + 1
    return window.first_day <= depart and ret <= window.last_day and rule.days_min <= days <= rule.days_max


def first_hour(slot: Slot, depart: date, origin: str, ctx: TripContext) -> int:
    """The local hour from which a trip may take off on ``depart`` at this home airport. The first day of a long weekend
    and of a break begins later than midnight, and on a class day an airport can have a later hour, after the last
    class."""
    if slot.trip_type != "long_weekend" and depart != _window(slot, ctx).first_day:
        return 0
    if ctx.calendar.is_class_day(depart):
        return ctx.rules.class_day_hour(origin)
    return ctx.rules.first_day_from_hour


def _first_weekday(start: date, weekday: int) -> date:
    return start + timedelta(days=(weekday - start.weekday()) % 7)


def _candidates(slot: Slot, ctx: TripContext) -> Iterator[tuple[date, date]]:
    """Pairs that can be options today, by (depart, return); is_option decides."""
    if slot.trip_type == "long_weekend":
        lw = ctx.rules.long_weekend
        depart = _first_weekday(ctx.first_depart, lw.depart_weekday)
        while depart + timedelta(days=lw.nights) <= ctx.last_return:
            yield depart, depart + timedelta(days=lw.nights)
            depart += timedelta(days=7)
        return
    window = _window(slot, ctx)
    rule = _break_rule(ctx.rules, slot.trip_type)
    depart = max(window.first_day, ctx.first_depart)
    while depart <= window.last_day:
        for days in range(rule.days_min, min(rule.days_max, (window.last_day - depart).days + 1) + 1):
            yield depart, depart + timedelta(days=days - 1)
        depart += timedelta(days=1)


def _options(slot: Slot, ctx: TripContext) -> Iterator[tuple[date, date]]:
    return ((d, r) for d, r in _candidates(slot, ctx) if is_option(slot, d, r, ctx))


@lru_cache(maxsize=64)
def slot_options(slot: Slot, ctx: TripContext) -> tuple[tuple[date, date], ...]:
    """Every option of the slot today, by (depart, return)."""
    return tuple(_options(slot, ctx))


# ---- eligibility ---------------------------------------------------------------------------------


def min_travel_minutes(km: float) -> int:
    """The fastest conceivable one-way time for a great-circle distance, rounded half up."""
    return math.floor(60 * (km / 900 + 0.4) + 0.5)


def nearest_origin_km(lat: float, lon: float, origins: Sequence[Origin]) -> float:
    """The great-circle distance from the nearest origin."""
    return min(haversine_km(o.lat, o.lon, lat, lon) for o in origins)


def eligible_trip_types(km: float, rules: TripRules) -> tuple[TripType, ...]:
    """The enabled trip types whose limit admits min_travel_minutes(km), in TRIP_TYPES order."""
    minutes = min_travel_minutes(km)
    eligible: list[TripType] = []
    for trip_type in TRIP_TYPES:
        limit = rules.limit_out(trip_type)
        if rules.enabled(trip_type) and (limit is None or minutes <= limit):
            eligible.append(trip_type)
    return tuple(eligible)


@dataclass(frozen=True, slots=True)
class CityFacts:
    """The city block of the nation bundle (§9.2)."""

    distance_km: float  # unrounded
    min_travel_minutes: int
    eligible: tuple[TripType, ...]


def city_facts(city: City, origins: Sequence[Origin], rules: TripRules) -> CityFacts:
    km = nearest_origin_km(city.lat, city.lon, origins)
    return CityFacts(distance_km=km, min_travel_minutes=min_travel_minutes(km), eligible=eligible_trip_types(km, rules))


# ---- the trip universe ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Trip:
    """One scoring unit: a city and an active slot."""

    key: str
    city: str
    iso2: str
    slot: Slot
    airports: tuple[str, ...]  # City.airports, catalog order
    tz: str | None  # City.tz
    home_zones: tuple[str, ...]  # the time zones of the home airports
    nation_index: int  # position of the nation in master order
    city_rank: int  # position of the city inside its nation (0 = primary)
    distance_km: float
    min_travel_minutes: int
    max_travel_minutes: int | None  # outbound limit
    return_max_travel_minutes: int | None  # outbound limit + return_slack_minutes, or None
    self_transfer: bool  # the search also allows a change to another ticket or airport on the way
    query: str  # trip_query

    @property
    def trip_type(self) -> TripType:
        return self.slot.trip_type

    @property
    def coverage_key(self) -> tuple[int, int, int]:
        """(city_rank, slot order, nation_index), lower first (§5.4)."""
        return (self.city_rank, self.slot.order, self.nation_index)


def _class_days(slot: Slot, ctx: TripContext) -> list[str]:
    """The class days on which a trip of the slot can leave, whatever day it is today."""
    if slot.trip_type == "long_weekend":
        days = []
        for term in ctx.calendar.terms:
            day = _first_weekday(term.first_day, ctx.rules.long_weekend.depart_weekday)
            while day <= term.last_day:
                days.append(day)
                day += timedelta(days=7)
    else:
        days = [_window(slot, ctx).first_day]
    return sorted({day.isoformat() for day in days if ctx.calendar.is_class_day(day)})


def trip_query(origins: Sequence[str], airports: Sequence[str], slot: Slot, self_transfer: bool, ctx: TripContext) -> str:
    """A fingerprint of everything that decides which offers a trip can have, except the day.

    Stored offers and the price history belong to one query, so a change of a rule starts the trips it concerns
    again. The order of airports, home areas and blackouts does not matter. 12 hexadecimal digits.
    """
    calendar, rules = ctx.calendar, ctx.rules
    if slot.trip_type == "long_weekend":
        lw = rules.long_weekend
        dates: list[object] = [lw.depart_weekday, lw.nights]
        if lw.last_day is not None:  # without one the fingerprint stays as it was before this rule existed
            dates.append(lw.last_day.isoformat())
        blackouts = calendar.blackouts
    else:
        window, rule = _window(slot, ctx), _break_rule(rules, slot.trip_type)
        dates = [window.first_day.isoformat(), window.last_day.isoformat(), rule.days_min, rule.days_max]
        blackouts = tuple(b for b in calendar.blackouts if b.first_day <= window.last_day and window.first_day <= b.last_day)
    parts: list[object] = [
        sorted(origins),
        sorted(sorted(area) for area in ctx.home_areas),
        sorted(airports),
        [*dates, ctx.horizon_days, ctx.min_lead_days],
        rules.first_day_from_hour,
        [rules.limit_out(slot.trip_type), rules.limit_back(slot.trip_type)],
        sorted([b.first_day.isoformat(), b.last_day.isoformat()] for b in blackouts),
        self_transfer,
    ]
    class_days = _class_days(slot, ctx)
    hours = [[origin, rules.class_day_hour(origin)] for origin in sorted(origins)]
    if class_days and any(hour != rules.first_day_from_hour for _, hour in hours):
        parts.append([class_days, hours])  # nothing is added for the other trips, so a term does not start them again
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:12]


def trip_universe(catalog: Catalog, ctx: TripContext) -> list[Trip]:
    """One trip per active slot and city eligible for its trip type, in catalog order: nation, city, slot."""
    slots = active_slots(ctx)
    rules = ctx.rules
    origins = [origin.iata for origin in catalog.origins]
    home_zones = tuple(dict.fromkeys(origin.tz for origin in catalog.origins))
    trips: list[Trip] = []
    for nation_index, nation in enumerate(catalog.nations):
        for city_rank, city in enumerate(nation.cities):
            facts = city_facts(city, catalog.origins, rules)
            for slot in slots:
                if slot.trip_type not in facts.eligible:
                    continue
                self_transfer = city.code in ctx.self_transfer
                trips.append(
                    Trip(
                        key=trip_key(city.code, slot.id),
                        city=city.code,
                        iso2=nation.iso2,
                        slot=slot,
                        airports=city.airports,
                        tz=city.tz,
                        home_zones=home_zones,
                        nation_index=nation_index,
                        city_rank=city_rank,
                        distance_km=facts.distance_km,
                        min_travel_minutes=facts.min_travel_minutes,
                        max_travel_minutes=rules.limit_out(slot.trip_type),
                        return_max_travel_minutes=rules.limit_back(slot.trip_type),
                        self_transfer=self_transfer,
                        query=trip_query(origins, city.airports, slot, self_transfer, ctx),
                    )
                )
    return trips


# ---- what an offer must fulfil --------------------------------------------------------------------

Misfit = Literal["airport", "dates", "time"]


def misfit(trip: Trip, offer: Offer, ctx: TripContext) -> Misfit | None:
    """Why an offer does not fit the trip, None when it fits. The only place that decides about an offer.

    airport: it does not use an airport of the city, or does not come back into the home area it started from.
    dates: leaving and coming home on these days is no option of the trip, it leaves before the first hour of that day
    at its airport (first_hour), or the flight home of a long weekend takes off on another day than it lands.
    time: a direction takes longer than its limit.
    """
    out, back = offer.outbound, offer.inbound
    if out.dest not in trip.airports or back.origin not in trip.airports:
        return "airport"
    if not any(out.origin in area and back.dest in area for area in ctx.home_areas):
        return "airport"
    depart, ret = date.fromisoformat(offer.depart_date), date.fromisoformat(offer.return_date)
    if not is_option(trip.slot, depart, ret, ctx):
        return "dates"
    if int(out.departs[11:13]) < first_hour(trip.slot, depart, out.origin, ctx):
        return "dates"
    if trip.trip_type == "long_weekend" and back.departs[:10] != offer.return_date:
        return "dates"
    for flight, limit in ((out, trip.max_travel_minutes), (back, trip.return_max_travel_minutes)):
        if limit is not None and flight.minutes > limit:
            return "time"
    return None


# ---- labels --------------------------------------------------------------------------------------


def _days(rule: BreakRule) -> str:
    # The counts rule without skywatch.words, which this module may not import (§1).
    if rule.days_min < rule.days_max:
        return f"{rule.days_min}+ days"
    return "1 day" if rule.days_min == 1 else f"{rule.days_min} days"


def slot_label(slot: Slot, ctx: TripContext) -> str:
    """'Long weekend' or 'Spring break, 8+ days' (without the plus when the rule allows one length only)."""
    if slot.trip_type == "long_weekend":
        return "Long weekend"
    return f"{_window(slot, ctx).name}, {_days(_break_rule(ctx.rules, slot.trip_type))}"


def trip_type_label(trip_type: TripType, rules: TripRules) -> str:
    """'Long weekend' or 'Break, 8+ days'."""
    if trip_type == "long_weekend":
        return "Long weekend"
    return f"Break, {_days(_break_rule(rules, trip_type))}"
