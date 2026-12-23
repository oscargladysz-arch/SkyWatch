"""Settings, secrets and the live guard (ARCHITECTURE.md §3, §3.1, §5.7, §14).

Every value that breaks a rule must end in a ConfigError that names its key, so that the owner finds the line.
The two autouse fixtures of tests/conftest.py are tested here as well: the network guard with the reserved host
`example.invalid` and the hermetic env.
"""

from __future__ import annotations

import os
import re
import socket
from collections.abc import Iterator
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from skywatch.catalog import load_catalog
from skywatch.config import (
    PLAIN_ENV_VARS,
    SECRET_ENV_VARS,
    AlertSettings,
    ConfigError,
    HistorySettings,
    KiwiSettings,
    ScheduleSettings,
    ScoringSettings,
    SearchSettings,
    Secrets,
    Settings,
    StateSettings,
    TelemetrySettings,
    live_lookups_allowed,
    load_settings,
    settings_from_dict,
)
from skywatch.models import TripType
from skywatch.paths import SETTINGS_PATH
from skywatch.trips import BreakRule, Calendar, LongWeekendRule, TripContext, TripRules, Window, trip_universe
from tests.fixtures.core import TEST_SETTINGS_PATH, TODAY

D = date.fromisoformat
NAN, INF = float("nan"), float("inf")
ORIGINS = ("EWR", "JFK", "PHL", "IAD", "BWI", "DCA")
AREAS = [["EWR", "JFK"], ["PHL"], ["IAD", "BWI", "DCA"]]
SELF_TRANSFER = tuple("BWN PBH VLI MTS HAH MSU HIR DIL INU MAJ PNI TBU TRW FUN BZV".split())
CLASS_HOURS = {"IAD": 17, "BWI": 17, "DCA": 16}  # the other home airports keep the hour of every first day
TERMS = (Window("spring-classes-2027", "Spring classes", D("2027-01-11"), D("2027-04-28")),)
BREAKS = (
    Window("spring-2027", "Spring break", D("2027-03-04"), D("2027-03-14")),
    Window("postgrad-2027", "After graduation", D("2027-05-17"), D("2027-07-16")),
)
BLACKOUTS = (
    Window("fall-finals-2026", "Fall finals", D("2026-12-11"), D("2026-12-17")),
    Window("spring-finals-2027", "Spring finals", D("2027-05-01"), D("2027-05-07")),
    Window("commencement-2027", "Commencement weekend", D("2027-05-13"), D("2027-05-16")),
)
EVERY_SECRET = {
    "TELEGRAM_BOT_TOKEN": "tg-token",
    "TELEGRAM_CHAT_ID": "4242",
    "RESEND_API_KEY": "re-key",
    "RESEND_FROM": "Deals <deals@example.invalid>",
    "ALERT_EMAIL_TO": "owner@example.invalid",
    "SMTP_HOST": "smtp.example.invalid",
    "SMTP_PORT": "465",
    "SMTP_USER": "smtp-user",
    "SMTP_PASS": "smtp-pass",
    "SMTP_FROM": "SkyWatch <smtp@example.invalid>",
}


def raw_settings() -> dict[str, Any]:
    """A fresh parse of the settings of the tests."""
    raw: dict[str, Any] = yaml.safe_load(TEST_SETTINGS_PATH.read_text(encoding="utf-8"))
    return raw


def settings(dotted: str = "", value: Any = None) -> Settings:
    """The settings of the tests with the key at `dotted` ("kiwi.enabled", "calendar.breaks.0.id") set to value."""
    raw = raw_settings()
    if dotted:
        *parents, last = dotted.split(".")
        node: Any = raw
        for name in parents:
            node = node[int(name)] if isinstance(node, list) else node[name]
        node[int(last) if isinstance(node, list) else last] = value
    return settings_from_dict(raw, env={})


def error(dotted: str, value: Any) -> str:
    """The message of the ConfigError that this value causes."""
    with pytest.raises(ConfigError) as caught:
        settings(dotted, value)
    return str(caught.value)


def key(dotted: str) -> str:
    """calendar.breaks.0.id as the messages write it: calendar.breaks[0].id"""
    return re.sub(r"\.(\d+)", r"[\1]", dotted)


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "settings.yaml"
    path.write_text(text, encoding="utf-8")
    return path


# ---- the two files and the defaults --------------------------------------------------------------


def test_the_settings_of_the_owner_load() -> None:
    # Every other test runs on tests/fixtures/settings.yaml. This one checks config/settings.yaml, whatever its values.
    owner = load_settings(SETTINGS_PATH, env={})
    catalog = load_catalog()
    catalog.validate(expected_origins=owner.origins, known_cities=owner.kiwi.self_transfer)
    trip_universe(catalog, TripContext.from_settings(owner, TODAY))


def test_the_settings_of_the_tests() -> None:
    s = load_settings()
    assert s.origins == ORIGINS
    assert s.home_areas == (("EWR", "JFK"), ("PHL",), ("IAD", "BWI", "DCA"))
    assert s.calendar.name == "GW spring 2027"
    assert (s.calendar.terms, s.calendar.breaks, s.calendar.blackouts) == (TERMS, BREAKS, BLACKOUTS)
    assert s.calendar.class_weekdays == (0, 1, 2, 3)  # Monday to Thursday
    assert s.calendar.note is not None and s.calendar.note.startswith("Winter break 2026-27 is not configured")
    assert s.trips == TripRules(first_day_from_hour=5, class_day_from_hour=tuple(sorted(CLASS_HOURS.items())))
    assert s.kiwi == KiwiSettings(self_transfer=SELF_TRANSFER)
    assert s.history == HistorySettings(min_baseline_days=3)
    others = (s.search, s.state, s.scoring, s.alerts, s.schedule, s.telemetry, s.dashboard_url)
    assert others == (
        SearchSettings(),
        StateSettings(),
        ScoringSettings(),
        AlertSettings(),
        ScheduleSettings(),
        TelemetrySettings(),
        None,
    )
    assert s.raw["home_areas"] == AREAS


def test_a_minimal_file_takes_everything_else_from_the_defaults(tmp_path: Path) -> None:
    s = load_settings(write(tmp_path, "schema_version: 2\norigins: [jfk, Ewr]\ncalendar: {name: Test}\n"), env={})
    assert s.origins == ("JFK", "EWR")
    assert s.home_areas == (("JFK",), ("EWR",))  # every home airport is an area of its own
    assert s.calendar == Calendar(name="Test", breaks=(), blackouts=(), note=None)
    assert s.search == SearchSettings("usd", "us", 365, 1)
    assert s.trips.long_weekend == LongWeekendRule(enabled=True, depart_weekday=3, nights=3, max_travel_minutes=360)
    assert (s.trips.break_8, s.trips.break_11) == (BreakRule(True, 8, 10, 600), BreakRule(True, 11, 21, 1440, 0))
    assert (s.trips.return_slack_minutes, s.trips.first_day_from_hour, s.trips.class_day_from_hour) == (45, 0, ())
    user_agent = "SkyWatch/1.0 (personal flight-deal monitor)"
    assert s.kiwi == KiwiSettings(True, "https://mcp.kiwi.com", user_agent, 60, 3, 250, 1200, 5, 15, ())
    assert (s.state, s.history) == (StateSettings(168), HistorySettings(180, 7, 60))
    assert (s.scoring, s.telemetry) == (ScoringSettings(40), TelemetrySettings(60))
    assert s.alerts == AlertSettings(True, 20, 72, 5, "route", 5, 30)
    assert s.schedule == ScheduleSettings("17 * * * *", 6, 30)
    assert s.dashboard_url is None


@pytest.mark.parametrize(
    "name", ["search", "trips", "kiwi", "state", "history", "scoring", "alerts", "schedule", "telemetry", "dashboard"]
)
def test_a_section_without_content_counts_as_left_out(name: str) -> None:
    raw = raw_settings()
    del raw[name]
    assert replace(settings(name, None), raw={}) == replace(settings_from_dict(raw, env={}), raw={})


def test_a_trip_type_keeps_its_own_defaults_for_the_keys_left_out() -> None:
    rules = settings("trips", {"long_weekend": {"nights": 4}, "break_8": {"days_max": 9}, "break_11": None}).trips
    assert rules.long_weekend == LongWeekendRule(True, 3, 4, 360)
    assert (rules.break_8, rules.break_11) == (BreakRule(True, 8, 9, 600), BreakRule(True, 11, 21, 1440, 0))
    rules = settings("trips", {"return_slack_minutes": 0, "long_weekend": {"max_travel_minutes": None}}).trips
    assert (rules.limit_out("long_weekend"), rules.limit_back("long_weekend")) == (None, None)
    assert (rules.limit_out("break_8"), rules.limit_back("break_8")) == (600, 600)


def test_a_trip_type_can_have_its_own_slack_for_the_flight_home() -> None:
    names: tuple[TripType, ...] = ("long_weekend", "break_8", "break_11")
    back = {"long_weekend": 405, "break_8": 645, "break_11": 1440}  # only the last one has a slack of its own: 0
    for own, limit in {"long_weekend": 390, "break_8": 630, "break_11": 1470}.items():
        rules = settings("trips", {own: {"return_slack_minutes": 30}}).trips
        assert [rules.limit_out(name) for name in names] == [360, 600, 1440]
        assert {name: rules.limit_back(name) for name in names} == {**back, own: limit}
    unlimited = settings("trips.break_11", {"max_travel_minutes": None, "return_slack_minutes": 30}).trips
    assert unlimited.limit_back("break_11") is None  # no limit stays no limit


def test_every_trip_type_can_be_switched_off_on_its_own() -> None:
    names: tuple[TripType, ...] = ("long_weekend", "break_8", "break_11")
    for name in names:
        rules = settings(f"trips.{name}.enabled", False).trips
        assert [other for other in names if not rules.enabled(other)] == [name]


def test_the_last_day_of_the_long_weekends_is_a_date_or_none() -> None:
    assert settings("trips.long_weekend.enabled", True).trips.long_weekend.last_day is None
    for value, day in ((D("2027-07-16"), D("2027-07-16")), ("2027-07-16", D("2027-07-16")), (None, None)):
        assert settings("trips.long_weekend.last_day", value).trips.long_weekend.last_day == day


def test_depart_weekday_is_read_as_a_value_of_date_weekday() -> None:
    week = {"MON": "2027-05-31", "TUE": "2027-06-01", "WED": "2027-06-02", "THU": "2027-06-03", "FRI": "2027-06-04"}
    for name, day in {**week, "SAT": "2027-06-05", "SUN": "2027-06-06"}.items():
        assert settings("trips.long_weekend.depart_weekday", name).trips.long_weekend.depart_weekday == D(day).weekday()


# ---- the calendar --------------------------------------------------------------------------------


def window(**fields: Any) -> dict[str, Any]:
    return {"id": "spring", "name": "Spring break", "first_day": "2027-03-04", "last_day": "2027-03-14", **fields}


def test_the_calendar_and_its_name_and_the_origins_are_required() -> None:
    for name in ("calendar", "origins"):
        raw = raw_settings()
        del raw[name]
        with pytest.raises(ConfigError, match=f"{name} is required"):
            settings_from_dict(raw, env={})
    assert error("calendar", None) == "calendar is required"
    assert error("calendar", {"breaks": []}) == "calendar.name is required"
    with pytest.raises(ConfigError, match="origins needs at least one airport"):
        settings_from_dict({"schema_version": 2, "origins": [], "calendar": {"name": "GW"}}, env={})


@pytest.mark.parametrize("name", ["id", "name", "first_day", "last_day"])
def test_every_break_blackout_and_term_needs_all_four_keys(name: str) -> None:
    incomplete = {k: v for k, v in window().items() if k != name}
    for section in ("calendar.breaks", "calendar.blackouts", "calendar.terms"):
        assert error(section, [window(id="ok"), incomplete]) == f"{section}[1].{name} is required"


def test_breaks_and_blackouts_are_sorted_and_their_dates_may_be_texts_or_dates() -> None:
    later = window(id="next", name="Next", first_day=D("2027-03-15"), last_day="2027-03-20")  # the day after spring
    blackouts = [
        window(id="b", first_day="2027-01-02", last_day="2027-01-02"),
        window(id="a", first_day="2027-01-02", last_day="2027-01-03"),
        window(id="spring"),  # a blackout may share its id and its days with a break
    ]
    raw = {"name": "GW", "note": "x" * 300, "breaks": [later, window()], "blackouts": blackouts}
    calendar = settings("calendar", raw).calendar
    assert calendar.breaks == (
        Window("spring", "Spring break", D("2027-03-04"), D("2027-03-14")),
        Window("next", "Next", D("2027-03-15"), D("2027-03-20")),
    )
    assert [b.id for b in calendar.blackouts] == ["a", "b", "spring"]
    assert calendar.note == "x" * 300


def test_the_terms_of_the_calendar_are_sorted_and_optional() -> None:
    fall = window(id="fall", name="Fall classes", first_day="2027-08-23", last_day="2027-12-06")
    spring = window(id="spring", name="Spring classes", first_day="2027-01-11", last_day="2027-04-28")
    calendar = settings("calendar", {"name": "GW", "terms": [fall, spring]}).calendar
    assert calendar.terms == (
        Window("spring", "Spring classes", D("2027-01-11"), D("2027-04-28")),
        Window("fall", "Fall classes", D("2027-08-23"), D("2027-12-06")),
    )
    for empty in ({"name": "GW"}, {"name": "GW", "terms": None}, {"name": "GW", "terms": []}):
        assert settings("calendar", empty).calendar.terms == ()


def test_the_days_with_classes_are_kept_in_the_order_of_the_week_and_without_the_key_are_all_seven() -> None:
    assert settings("calendar.class_weekdays", ["FRI", "MON"]).calendar.class_weekdays == (0, 4)
    assert settings("calendar", {"name": "GW"}).calendar.class_weekdays == (0, 1, 2, 3, 4, 5, 6)


@pytest.mark.parametrize("hours", [CLASS_HOURS, {"JFK": 21}, {"EWR": 0, "DCA": 23}, dict.fromkeys(ORIGINS, 18)])
def test_a_home_airport_can_have_its_own_hour_for_class_days_and_the_others_keep_that_of_every_first_day(
    hours: dict[str, int],
) -> None:
    rules = settings("trips.class_day_from_hour", hours).trips
    assert {code: rules.class_day_hour(code) for code in ORIGINS} == dict.fromkeys(ORIGINS, 5) | hours


def test_the_case_and_the_order_of_the_airports_with_an_hour_do_not_matter() -> None:
    other_case_and_order = {code.lower(): hour for code, hour in reversed(CLASS_HOURS.items())}
    assert settings("trips.class_day_from_hour", other_case_and_order).trips == settings().trips


@pytest.mark.parametrize("missing", ["left out", None, {}])
def test_without_hours_for_a_class_day_the_hour_of_the_first_day_counts(missing: Any) -> None:
    trips = {"first_day_from_hour": 6} | ({} if missing == "left out" else {"class_day_from_hour": missing})
    rules = settings("trips", trips).trips
    assert {rules.class_day_hour(code) for code in ORIGINS} == {6}


# ---- values that are refused ---------------------------------------------------------------------

BAD_HOME_AREAS: list[Any] = [
    "EWR",
    {"ny": ["EWR", "JFK"]},
    True,
    [],
    ["EWR", "JFK", "PHL", "IAD", "BWI", "DCA"],
    [["EWR", "JFK"], ["PHL"]],  # airports missing
    [["EWR", "JFK"], ["PHL"], ["IAD", "BWI", "DCA", "LGA"]],  # one too many
    [["EWR", "JFK"], ["PHL"], ["IAD", "BWI", "DCA"], ["EWR"]],  # one in two areas
    [["EWR", "JFK", "EWR"], ["PHL"], ["IAD", "BWI", "DCA"]],  # one twice in its area
    [["EWR", "JFK"], ["PHL"], [], ["IAD", "BWI", "DCA"]],  # an empty area
    [["EWR", "JFK"], None, ["PHL"], ["IAD", "BWI", "DCA"]],
    [["EWR", "JFK"], ["PHL"], ["IAD", "BWI", 5]],
    [["EWR", "JFK"], ["PHL"], ["IAD", "BWI", "DC"]],
]
BAD_BASE_URLS: list[Any] = [
    "",
    "https://",
    "mcp.kiwi.com",
    "http://mcp.kiwi.com",
    "ftp://mcp.kiwi.com",
    "https://mcp.kiwi.com/a b",
    "http://localhost.example.org",
    "http://127.0.0.1.example.org",
    "http://localhost@example.org",
    "http://192.168.0.1",
    5,
    None,
]
COUNTS = ("timeout_seconds", "min_gap_seconds", "max_requests_per_run", "time_budget_seconds", "max_error_streak")
REFUSED: dict[str, list[Any]] = {
    "schema_version": [1, 3, "2", 2.0, True, None],
    "origins": [[], None, "EWR", ["EWR", "ewr"], ["EWR", 5], ["EWR", ""], ["EWR", "NEWR"], ["E R"]],
    "home_areas": BAD_HOME_AREAS,
    "search.currency": ["eur", "USD", None],
    "search.market": ["", "usa", "US", 5, None],
    "search.min_lead_days": [-1, 0.5, 3_000_000],  # 3 million days: past the last day that Python knows
    "search.horizon_days": [0, -365, 365.0, 3_000_000],
    "calendar": [["GW"], "GW", 2027],
    "calendar.name": ["", "   ", 2027, None],
    "calendar.note": ["", " ", "x" * 301, 5],
    "calendar.breaks": ["spring", {"id": "x"}, 5],
    "calendar.blackouts": ["finals"],
    "calendar.terms": ["spring", {"id": "x"}, 5, ["spring-2027"]],
    "calendar.terms.0.id": ["Spring", None],
    "calendar.terms.0.first_day": [D("2027-04-29"), "2027-1-11"],
    "calendar.class_weekdays": ["MON", [], ["mon"], ["MONDAY"], [0], ["MON", None], ["MON", "TUE", "MON"], {"MON": 1}, None],
    "calendar.breaks.0": ["spring-2027", None],
    "calendar.breaks.0.id": ["", "Spring-2027", "spring 2027", "spring-2027\n", 2027, None],
    "calendar.breaks.1.id": ["spring-2027"],  # used twice
    "calendar.blackouts.2.id": ["fall-finals-2026"],
    "calendar.breaks.0.name": ["", " ", None],
    "calendar.breaks.0.first_day": [D("2027-03-15"), "2027-3-4", "2027-02-30", "20270304", "2027-W09-4", 2027, None],
    "calendar.breaks.1.last_day": ["2027-06-31", "2027-13-01", datetime(2027, 7, 16, 12), "2027-07-16T12:00", True],
    "trips": [["long_weekend"], "THU", 5],
    "trips.return_slack_minutes": [-1, 4.5, None],
    "trips.first_day_from_hour": [-1, 24, 5.5, 5.0, "5", "05:00", None],
    "trips.class_day_from_hour": [
        17,
        ["DCA"],
        {5: 20},
        *[{"DCA": hour} for hour in (-1, 24, 16.5, "16", "16:00", True, None)],
    ],
    "trips.long_weekend": ["THU", ["THU"]],
    "trips.long_weekend.enabled": ["yes", 1, None],
    "trips.long_weekend.depart_weekday": ["thu", "THURSDAY", 3, None],
    "trips.long_weekend.nights": [0, -1, 3.0, None],
    "trips.long_weekend.max_travel_minutes": [0, -5, 360.5],
    "trips.long_weekend.return_slack_minutes": [-1, 4.5, None],
    "trips.long_weekend.last_day": ["2027-06-31", "July 16", 2027, True, datetime(2027, 7, 16, 12)],
    "trips.break_8.max_travel_minutes": [0, 600.5],
    "trips.break_8.return_slack_minutes": [-1, "0", None],
    "trips.break_8": [[8, 10], 8],
    "trips.break_8.days_min": [8.0, None],
    "trips.break_11.days_max": ["21", None],
    "kiwi": [["enabled"], "yes", 5],
    "kiwi.enabled": ["true", 1, None],
    "kiwi.base_url": BAD_BASE_URLS,
    "kiwi.user_agent": [5, None],
    **{f"kiwi.{name}": [0, -1, 1.5, None] for name in COUNTS},
    "kiwi.recheck_deals": [-1, 1.5, None],
    "kiwi.self_transfer": ["BWN", {"BWN": 1}, None, [5], [""], ["BW"], ["BWNX"], ["B N"], ["BWN", "PBH", "BWN"]],
    "state.fare_ttl_hours": [0, -1, 168.5, None],
    "history.window_days": [0, -1, 3651, 180.5, 3],  # as many as the 3 days of history that a verdict needs
    "history.min_baseline_days": [0, -1, 180, 181, 2.5],  # 180: as long as the window
    "history.sparkline_days": [0, 61, 30.5],
    "scoring.clamp_pct": [0, -40],
    "alerts.enabled": [1, "yes"],
    "alerts.min_drop_pct": [0, -1, 100.1, 101],
    "alerts.cooldown_hours": [-1, 720.5],  # 720 hours are the 30 days that the ledger keeps
    "alerts.rearm_drop_pct": [-1, 101],
    "alerts.cooldown_scope": ["trip", None],
    "alerts.telegram_max_cards": [0, 2.5],
    "alerts.ledger_retention_days": [-1, 2, 3_000_000],  # 2 days are shorter than the cooldown of 72 hours
    "schedule.cron": [17, None],
    "schedule.cadence_hours": [0, 6.5],
    "schedule.tolerance_minutes": [-1, 360],
    "telemetry.max_runs": [0, 61],
    "dashboard": ["https://example.invalid/", 5],
    "dashboard.url": [5, True],
}


@pytest.mark.parametrize(
    ("dotted", "value"),
    [pytest.param(name, value, id=f"{name}={value!r}"[:80]) for name, values in REFUSED.items() for value in values],
)
def test_a_value_that_breaks_a_rule_is_refused_with_its_key(dotted: str, value: Any) -> None:
    assert key(dotted) in error(dotted, value)


@pytest.mark.parametrize(
    ("dotted", "value", "message"),
    [
        ("trips.break_8.days_min", 0, "trips.break_8 needs 1 <= days_min <= days_max"),
        ("trips.break_8.days_max", 7, "trips.break_8 needs 1 <= days_min <= days_max"),
        ("trips.break_11.days_min", 22, "trips.break_11 needs 1 <= days_min <= days_max"),
        ("calendar.breaks.1.first_day", D("2027-03-14"), "calendar.breaks spring-2027 and postgrad-2027 overlap"),
        ("trips.class_day_from_hour", {"DCA": 16, "LGA": 20}, "trips.class_day_from_hour names LGA, which is not in origins"),
        ("trips.class_day_from_hour", {**CLASS_HOURS, "dca": 16}, "trips.class_day_from_hour names DCA twice"),
    ],
)
def test_two_values_that_exclude_each_other_are_refused(dotted: str, value: Any, message: str) -> None:
    assert error(dotted, value) == message


def numbers(section: dict[str, Any], path: str = "") -> Iterator[str]:
    """The dotted keys of all numbers in this section of the settings."""
    for name, value in section.items():
        if isinstance(value, dict):
            yield from numbers(value, f"{path}{name}.")
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            yield path + name


NUMBERS = [*numbers(raw_settings())]


@pytest.mark.parametrize("dotted", NUMBERS)
def test_no_number_may_be_nan_infinite_a_text_or_true(dotted: str) -> None:
    for value in (NAN, INF, -INF, "7", True, False):
        assert key(dotted) in error(dotted, value), value


def test_the_walk_over_the_numbers_finds_every_section() -> None:
    assert len(NUMBERS) >= 30
    others = {"trips.first_day_from_hour", "trips.class_day_from_hour.DCA", "alerts.min_drop_pct"}
    assert {f"kiwi.{name}" for name in COUNTS} | others < set(NUMBERS)


UNKNOWN = """
    google_calendar travelpayouts serpapi snapshots health Origins home_area
    trips.search_nights trips.break_8.search_nights trips.break_11.search_nights
    trips.weekend trips.long_weekend.days_min trips.break_8.nights trips.break_8.class_day_from_hour
    calendar.holidays calendar.term calendar.terms.0.label calendar.breaks.0.label
    kiwi.plan kiwi.source_horizon_days kiwi.cookie search.max_stops search.flex state.ttl history.days
    scoring.clamp alerts.include_flex alerts.require_verified schedule.hours telemetry.runs dashboard.link
""".split()


@pytest.mark.parametrize("dotted", UNKNOWN)
def test_a_key_that_skywatch_does_not_know_is_refused_by_name(dotted: str) -> None:
    message = error(dotted, {"enabled": True})
    assert message.startswith("unknown ") and message.endswith(f"key {key(dotted)}")


# ---- values that are accepted --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("dotted", "values"),
    [
        ("search.min_lead_days", [0]),
        ("search.horizon_days", [1]),
        ("calendar.note", [None, "x" * 300]),
        ("trips.return_slack_minutes", [0]),
        ("trips.first_day_from_hour", [0, 23]),
        ("trips.long_weekend.nights", [1]),
        ("trips.break_11.max_travel_minutes", [1, None]),
        ("trips.break_11.return_slack_minutes", [0, 90]),
        ("kiwi.enabled", [False]),
        *[(f"kiwi.{name}", [1]) for name in COUNTS],
        ("kiwi.recheck_deals", [0]),
        ("kiwi.base_url", ["https://example.org/x", "http://127.0.0.1:8080", "http://localhost", "http://localhost/x"]),
        ("state.fare_ttl_hours", [1]),
        ("history.window_days", [4, 3650]),
        ("history.min_baseline_days", [1, 179]),
        ("history.sparkline_days", [1, 60]),
        ("scoring.clamp_pct", [0.5, 40.5]),
        ("alerts.min_drop_pct", [0.1, 12.5, 100]),
        ("alerts.cooldown_hours", [0, 1.5, 720]),
        ("alerts.rearm_drop_pct", [0, 100]),
        ("alerts.telegram_max_cards", [1]),
        ("alerts.ledger_retention_days", [3]),
        ("alerts.cooldown_scope", ["route_dates"]),
        ("schedule.cadence_hours", [1]),
        ("schedule.tolerance_minutes", [0, 359]),
        ("telemetry.max_runs", [1]),
    ],
)
def test_a_value_at_the_edge_of_its_rule_is_kept_as_it_is(dotted: str, values: list[Any]) -> None:
    for value in values:
        found: Any = settings(dotted, value)
        for name in dotted.split("."):
            found = getattr(found, name)
        assert found == value


@pytest.mark.parametrize(
    ("value", "areas"),
    [
        ([["ewr", "Jfk"], ["PHL"], ["dca", "IAD", "BWI"]], (("EWR", "JFK"), ("PHL",), ("DCA", "IAD", "BWI"))),
        ([["DCA", "BWI", "IAD", "PHL", "JFK", "EWR"]], (("DCA", "BWI", "IAD", "PHL", "JFK", "EWR"),)),
        ([[code] for code in ORIGINS], tuple((code,) for code in ORIGINS)),
        (None, tuple((code,) for code in ORIGINS)),
    ],
    ids=["other case and order", "one area", "each on its own", "nothing"],
)
def test_home_areas_hold_every_home_airport_once(value: Any, areas: tuple[tuple[str, ...], ...]) -> None:
    assert settings("home_areas", value).home_areas == areas


def test_the_cities_with_a_self_transfer_are_codes_of_letters_or_digits() -> None:
    assert settings("kiwi.self_transfer", ["TRW", "A1B", "123"]).kiwi.self_transfer == ("TRW", "A1B", "123")
    assert settings("kiwi.self_transfer", []).kiwi.self_transfer == ()


# ---- the file itself -----------------------------------------------------------------------------


def test_a_missing_file_raises_file_not_found(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_settings(tmp_path / "missing.yaml")


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("last_day: 2027-06-31", "calendar.breaks[1].last_day must be a date written YYYY-MM-DD, not '2027-06-31'"),
        ("last_day: '2027-06-31'", "calendar.breaks[1].last_day must be a date written YYYY-MM-DD, not '2027-06-31'"),
        ("last_day: 2027-7-16", "calendar.breaks[1].last_day must be a date written YYYY-MM-DD, not '2027-7-16'"),
        ("last_day: 2027-07-32", "calendar.breaks[1].last_day must be a date written YYYY-MM-DD, not '2027-07-32'"),
    ],
)
def test_an_impossible_date_in_the_file_is_named_with_its_key(tmp_path: Path, line: str, message: str) -> None:
    text = TEST_SETTINGS_PATH.read_text(encoding="utf-8")
    assert text.count("last_day: 2027-07-16") == 1
    with pytest.raises(ConfigError) as caught:
        load_settings(write(tmp_path, text.replace("last_day: 2027-07-16", line)))
    assert str(caught.value) == message


@pytest.mark.parametrize("value", [".nan", ".inf", "-.inf", "1.0e+999", "yes", "'40'", "40%"])
def test_a_number_that_yaml_reads_as_something_else_is_refused(tmp_path: Path, value: str) -> None:
    text = TEST_SETTINGS_PATH.read_text(encoding="utf-8").replace("clamp_pct: 40", f"clamp_pct: {value}")
    with pytest.raises(ConfigError, match=r"scoring\.clamp_pct"):
        load_settings(write(tmp_path, text))


@pytest.mark.parametrize(
    "text",
    [
        "schema_version: [2\n",
        "search:\n\tcurrency: usd\n",
        "search: {currency: usd\nkiwi: {}\n",
        "calendar: {name: 'GW}\n",
        "schema_version: 2\n---\nschema_version: 2\n",
        "calendar: *missing\n",
        "name: a\x07b\n",
        "? [a, b]\n: c\n",
        "home: !!python/name:os.system\n",
        "- schema_version\n- 2\n",
        "just a sentence",
        "",
        "# only a comment\n",
    ],
)
def test_a_broken_file_raises_config_error(tmp_path: Path, text: str) -> None:
    with pytest.raises(ConfigError):
        load_settings(write(tmp_path, text))


def test_a_file_in_another_encoding_raises_config_error(tmp_path: Path) -> None:
    text = TEST_SETTINGS_PATH.read_text(encoding="utf-8").replace("Spring break", "Frühling")
    assert load_settings(write(tmp_path, text)).calendar.breaks[0].name == "Frühling"
    for encoding in ("latin-1", "utf-16"):
        path = tmp_path / f"{encoding}.yaml"
        path.write_bytes(text.encode(encoding))
        with pytest.raises(ConfigError, match="is not valid YAML"):
            load_settings(path)


def test_settings_from_dict_refuses_anything_but_a_mapping() -> None:
    nothing: Any = []
    with pytest.raises(ConfigError, match="settings must be a mapping"):
        settings_from_dict(nothing, env={})


# ---- overrides and the dashboard url --------------------------------------------------------------


def test_overrides_are_merged_deep_into_the_file() -> None:
    changed = load_settings(
        overrides={
            "kiwi": {"max_requests_per_run": 12, "self_transfer": ["FUN"]},
            "alerts": {"enabled": False},
            "calendar": {"breaks": []},
            "trips": {"class_day_from_hour": None},  # else it names airports that are no origins now
            "origins": ["jfk"],
            "home_areas": [["JFK"]],
        }
    )
    assert changed.kiwi == KiwiSettings(max_requests_per_run=12, self_transfer=("FUN",))
    assert changed.alerts == AlertSettings(enabled=False)
    assert (changed.calendar.breaks, changed.calendar.blackouts) == ((), BLACKOUTS)
    assert (changed.origins, changed.home_areas) == (("JFK",), (("JFK",),))
    assert (changed.raw["kiwi"]["max_requests_per_run"], changed.raw["kiwi"]["min_gap_seconds"]) == (12, 3)
    assert load_settings().kiwi.max_requests_per_run == 250


def test_an_override_may_empty_a_section_or_fill_one_that_the_file_leaves_out(tmp_path: Path) -> None:
    assert load_settings(overrides={"kiwi": None}).kiwi == KiwiSettings()
    path = write(tmp_path, "schema_version: 2\norigins: [JFK]\ncalendar: {name: Test}\nkiwi:\n")
    s = load_settings(path, overrides={"kiwi": {"enabled": False}, "history": {"window_days": 90}}, env={})
    assert (s.kiwi, s.history) == (KiwiSettings(enabled=False), HistorySettings(window_days=90))


def test_overrides_are_validated_like_the_file() -> None:
    with pytest.raises(ConfigError, match=r"unknown key alerts\.require_verified"):
        load_settings(overrides={"alerts": {"require_verified": True}})
    with pytest.raises(ConfigError, match="home_areas must hold every airport of origins exactly once"):
        load_settings(overrides={"origins": ["JFK"]})


def test_the_env_dashboard_url_wins_over_the_file() -> None:
    file = {"dashboard": {"url": "https://file.example.invalid/"}}
    env = {"SKYWATCH_DASHBOARD_URL": " https://env.example.invalid/SkyWatch/ "}
    assert load_settings(overrides=file, env=env).dashboard_url == "https://env.example.invalid/SkyWatch/"
    for blank in ({}, {"SKYWATCH_DASHBOARD_URL": "  "}):
        assert load_settings(overrides=file, env=blank).dashboard_url == "https://file.example.invalid/"
    assert load_settings(overrides={"dashboard": {"url": ""}}, env={}).dashboard_url is None


def test_without_env_the_dashboard_url_comes_from_os_environ(monkeypatch: pytest.MonkeyPatch) -> None:
    assert load_settings().dashboard_url is None
    monkeypatch.setenv("SKYWATCH_DASHBOARD_URL", "https://owner.example.invalid/SkyWatch/")
    assert load_settings().dashboard_url == "https://owner.example.invalid/SkyWatch/"
    assert load_settings(env={}).dashboard_url is None


# ---- secrets ------------------------------------------------------------------------------------


def test_the_names_of_the_environment_variables() -> None:
    assert SECRET_ENV_VARS == tuple(EVERY_SECRET)
    assert set(PLAIN_ENV_VARS) == {
        "SKYWATCH_DASHBOARD_URL",
        "SKYWATCH_ALLOW_LIVE",
        "GITHUB_ACTIONS",
        "RUNNER_ENVIRONMENT",
        "ACT",
        "GITHUB_OUTPUT",
    }


def test_secrets_from_env_reads_every_alert_name() -> None:
    secrets = Secrets.from_env({**EVERY_SECRET, "SERPAPI_KEY": "sk"})
    assert secrets == Secrets(
        telegram_bot_token="tg-token",
        telegram_chat_id="4242",
        resend_api_key="re-key",
        resend_from="Deals <deals@example.invalid>",
        alert_email_to="owner@example.invalid",
        smtp_host="smtp.example.invalid",
        smtp_port=465,
        smtp_user="smtp-user",
        smtp_pass="smtp-pass",
        smtp_from="SkyWatch <smtp@example.invalid>",
    )
    # The form for logs holds the ten names in order and none of the values.
    assert list(secrets.redacted().items()) == [(name, "set") for name in EVERY_SECRET]


def test_missing_and_blank_secrets() -> None:
    empty = Secrets.from_env({})
    assert empty == Secrets() == Secrets.from_env({name: "  " for name in SECRET_ENV_VARS})
    assert empty.resend_from == "SkyWatch <onboarding@resend.dev>"
    assert empty.redacted() == dict.fromkeys(SECRET_ENV_VARS, "missing")
    ports = {" 587 ": 587, "not a port": None}
    assert {text: Secrets.from_env({"SMTP_PORT": text}).smtp_port for text in ports} == ports


def test_secrets_from_env_defaults_to_os_environ(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tg-token")
    assert Secrets.from_env() == Secrets(telegram_bot_token="tg-token")


@pytest.mark.parametrize(
    ("needed", "present"),
    [
        (("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"), {"telegram"}),
        (("RESEND_API_KEY", "ALERT_EMAIL_TO"), {"resend", "email"}),
        (("SMTP_HOST", "SMTP_USER", "SMTP_PASS", "ALERT_EMAIL_TO"), {"smtp", "email"}),
    ],
)
def test_a_channel_needs_all_of_its_secrets(needed: tuple[str, ...], present: set[str]) -> None:
    def channels(names: tuple[str, ...]) -> set[str]:
        secrets = Secrets.from_env({name: EVERY_SECRET[name] for name in names})
        return {name for name in ("telegram", "resend", "smtp", "email") if getattr(secrets, f"has_{name}")}

    assert channels(needed) == present
    for missing in needed:
        assert channels(tuple(name for name in needed if name != missing)) == set(), missing


# ---- the live guard ------------------------------------------------------------------------------

HOSTED = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}


@pytest.mark.parametrize(
    ("env", "allowed"),
    [
        (HOSTED, True),
        ({"SKYWATCH_ALLOW_LIVE": "1"}, True),
        ({**HOSTED, "SKYWATCH_ALLOW_LIVE": "1", "ACT": "true"}, True),
        ({"SKYWATCH_ALLOW_LIVE": "1", "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "self-hosted"}, True),
        ({}, False),
        ({"GITHUB_ACTIONS": "true"}, False),
        ({"RUNNER_ENVIRONMENT": "github-hosted"}, False),
        ({"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "self-hosted"}, False),
        ({**HOSTED, "ACT": "true"}, False),
        ({**HOSTED, "ACT": ""}, False),
        ({"GITHUB_ACTIONS": "True", "RUNNER_ENVIRONMENT": "github-hosted"}, False),
        ({"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "GitHub-hosted"}, False),
        *[({"SKYWATCH_ALLOW_LIVE": value}, False) for value in ("0", "yes", "true", " 1", "")],
    ],
)
def test_live_lookups_need_a_github_hosted_runner_or_the_switch(env: dict[str, str], allowed: bool) -> None:
    assert live_lookups_allowed(env) is allowed


def test_the_live_guard_reads_os_environ_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in HOSTED.items():
        monkeypatch.setenv(name, value)
    assert live_lookups_allowed() is True
    monkeypatch.setenv("ACT", "true")
    assert live_lookups_allowed() is False


# ---- the autouse fixtures of conftest.py --------------------------------------------------------


def test_the_env_of_every_test_is_hermetic() -> None:
    assert not {*SECRET_ENV_VARS, *PLAIN_ENV_VARS} & set(os.environ)
    assert live_lookups_allowed() is False


def test_the_network_guard_blocks_name_lookups_and_connections() -> None:
    for host in ("example.invalid", b"example.invalid"):
        with pytest.raises(RuntimeError, match="network"):
            socket.getaddrinfo(host, 443)
    with pytest.raises(RuntimeError, match="network"):
        socket.create_connection(("example.invalid", 443), timeout=1)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        for connect in (sock.connect, sock.connect_ex):
            with pytest.raises(RuntimeError, match="network"):
                connect(("example.invalid", 443))


def test_the_network_guard_lets_loopback_through() -> None:
    assert socket.getaddrinfo("127.0.0.1", 80, type=socket.SOCK_STREAM)


def test_a_key_that_occurs_twice_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "settings.yaml"
    path.write_text(TEST_SETTINGS_PATH.read_text(encoding="utf-8") + "\nstate:\n  fare_ttl_hours: 24\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="state occurs twice"):
        load_settings(path)


@pytest.mark.parametrize("name", ["", " ", "SkyWatch\n", "Sky\u00e9"])
def test_the_user_agent_must_be_a_header_text(tmp_path: Path, name: str) -> None:
    doc = yaml.safe_load(TEST_SETTINGS_PATH.read_text(encoding="utf-8"))
    doc["kiwi"]["user_agent"] = name
    path = tmp_path / "settings.yaml"
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")
    with pytest.raises(ConfigError, match="kiwi.user_agent"):
        load_settings(path)
