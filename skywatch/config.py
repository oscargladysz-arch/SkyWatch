"""Settings (config/settings.yaml), secrets (environment variables) and the live guard. ARCHITECTURE.md §3, §5.7.

`load_settings` is the only parser of the settings file. Modules receive a `Settings` and a `Secrets`.
"""

from __future__ import annotations

import math
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Literal, TypeVar, get_args, get_origin, get_type_hints

import yaml

from .paths import SETTINGS_PATH
from .trips import Calendar, TripRules, parse_calendar, parse_trip_rules

_SCHEMA_VERSION = 2
_MAX_DAYS = 3650  # the upper limit of every day count, far from the end of the calendar
_CODE = re.compile(r"[A-Z0-9]{3}")
_BASE_URL = re.compile(r"https://\S+|http://(127\.0\.0\.1|localhost)(:\d+)?(/\S*)?")
_HEADER_TEXT = re.compile(r"[!-~]([ -~]*[!-~])?")
_DEFAULT_RESEND_FROM = "SkyWatch <onboarding@resend.dev>"


class ConfigError(ValueError):
    """The settings break a rule of ARCHITECTURE.md §3."""


@dataclass(frozen=True, slots=True)
class SearchSettings:
    currency: str = "usd"
    market: str = "us"
    horizon_days: int = 365
    min_lead_days: int = 1


@dataclass(frozen=True, slots=True)
class KiwiSettings:
    enabled: bool = True
    base_url: str = "https://mcp.kiwi.com"
    user_agent: str = "SkyWatch/1.0 (personal flight-deal monitor)"
    timeout_seconds: int = 60
    min_gap_seconds: int = 3
    max_requests_per_run: int = 250
    time_budget_seconds: int = 1200
    max_error_streak: int = 5
    recheck_deals: int = 15
    self_transfer: tuple[str, ...] = ()  # city codes: their searches also allow a self-transfer


@dataclass(frozen=True, slots=True)
class StateSettings:
    fare_ttl_hours: int = 168


@dataclass(frozen=True, slots=True)
class HistorySettings:
    window_days: int = 180
    min_baseline_days: int = 7
    sparkline_days: int = 60


@dataclass(frozen=True, slots=True)
class ScoringSettings:
    clamp_pct: float = 40


@dataclass(frozen=True, slots=True)
class AlertSettings:
    enabled: bool = True
    min_drop_pct: float = 20
    cooldown_hours: float = 72
    rearm_drop_pct: float = 5
    cooldown_scope: Literal["route", "route_dates"] = "route"
    telegram_max_cards: int = 5
    ledger_retention_days: int = 30


@dataclass(frozen=True, slots=True)
class ScheduleSettings:
    cron: str = "17 * * * *"
    cadence_hours: int = 6
    tolerance_minutes: int = 30


@dataclass(frozen=True, slots=True)
class TelemetrySettings:
    max_runs: int = 60


@dataclass(frozen=True, slots=True)
class Settings:
    origins: tuple[str, ...]  # upper-cased, order kept
    home_areas: tuple[tuple[str, ...], ...]  # every origin in exactly one of them
    search: SearchSettings
    calendar: Calendar
    trips: TripRules
    kiwi: KiwiSettings
    state: StateSettings
    history: HistorySettings
    scoring: ScoringSettings
    alerts: AlertSettings
    schedule: ScheduleSettings
    telemetry: TelemetrySettings
    dashboard_url: str | None = None  # env SKYWATCH_DASHBOARD_URL, else dashboard.url
    raw: Mapping[str, Any] = field(default_factory=dict)  # the merged YAML, for diagnostics only


_TOP_LEVEL_KEYS = (
    "schema_version",
    "origins",
    "home_areas",
    "search",
    "calendar",
    "trips",
    "kiwi",
    "state",
    "history",
    "scoring",
    "alerts",
    "dashboard",
    "schedule",
    "telemetry",
)

_TYPE_CHECKS: dict[Any, tuple[Callable[[Any], bool], str]] = {
    bool: (lambda v: isinstance(v, bool), "true or false"),
    int: (lambda v: isinstance(v, int) and not isinstance(v, bool), "an integer"),
    float: (lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v), "a finite number"),
    str: (lambda v: isinstance(v, str), "a string"),
}

_Section = TypeVar("_Section")


def _typed(value: Any, hint: Any, key: str) -> Any:
    if get_origin(hint) is Literal:
        choices = get_args(hint)
        if value not in choices:
            raise ConfigError(f"{key} must be one of {', '.join(choices)}")
        return value
    if get_origin(hint) is tuple:
        return _codes(value, key)
    check, expected = _TYPE_CHECKS[hint]
    if not check(value):
        raise ConfigError(f"{key} must be {expected}")
    return value


def _section(cls: type[_Section], value: Any, key: str) -> _Section:
    """Build a settings dataclass from its YAML section; absent keys keep their defaults."""
    if value is None:
        value = {}
    if not isinstance(value, Mapping):
        raise ConfigError(f"{key} must be a mapping")
    hints = get_type_hints(cls)
    names = [f.name for f in fields(cls)]
    for name in value:
        if name not in names:
            raise ConfigError(f"unknown key {key}.{name}")
    return cls(**{name: _typed(value[name], hints[name], f"{key}.{name}") for name in names if name in value})


def _codes(value: Any, key: str) -> tuple[str, ...]:
    """A list of distinct airport or city codes, upper-cased."""
    if not isinstance(value, (list, tuple)):
        raise ConfigError(f"{key} must be a list of codes such as JFK")
    codes = [item.upper() if isinstance(item, str) else "" for item in value]
    for item, code in zip(value, codes):
        if not _CODE.fullmatch(code):
            raise ConfigError(f"{key}: {item!r} is not a code such as JFK")
    if len(set(codes)) != len(codes):
        raise ConfigError(f"{key} must be distinct")
    return tuple(codes)


def _origins(value: Any) -> tuple[str, ...]:
    codes = _codes(value, "origins")
    if not codes:
        raise ConfigError("origins needs at least one airport")
    return codes


def _home_areas(value: Any, origins: tuple[str, ...]) -> tuple[tuple[str, ...], ...]:
    """The groups of home airports a trip starts and ends in; without the key every airport is its own."""
    if value is None:
        return tuple((code,) for code in origins)
    if not isinstance(value, (list, tuple)):
        raise ConfigError("home_areas must be a list of lists of home airports")
    areas = tuple(_codes(area, f"home_areas[{index}]") for index, area in enumerate(value))
    if () in areas or sorted(code for area in areas for code in area) != sorted(origins):
        raise ConfigError("home_areas must hold every airport of origins exactly once, and no empty list")
    return areas


def _dashboard_url(value: Any, env: Mapping[str, str]) -> str | None:
    if value is None:
        value = {}
    if not isinstance(value, Mapping):
        raise ConfigError("dashboard must be a mapping")
    for name in value:
        if name != "url":
            raise ConfigError(f"unknown key dashboard.{name}")
    url = value.get("url")
    if url is not None and not isinstance(url, str):
        raise ConfigError("dashboard.url must be a string or null")
    return (env.get("SKYWATCH_DASHBOARD_URL") or "").strip() or url or None


def _check_rules(s: Settings) -> None:
    """The validation rules of §3 that go beyond types."""
    kiwi, history, alerts, schedule = s.kiwi, s.history, s.alerts, s.schedule
    rules: list[tuple[bool, str]] = [
        (s.search.currency == "usd", "search.currency must be usd (every price is asked for and shown in USD)"),
        (re.fullmatch("[a-z]{2}", s.search.market) is not None, "search.market must be a country code such as us"),
        (0 <= s.search.min_lead_days <= _MAX_DAYS, f"search.min_lead_days must be between 0 and {_MAX_DAYS}"),
        (1 <= s.search.horizon_days <= _MAX_DAYS, f"search.horizon_days must be between 1 and {_MAX_DAYS}"),
    ]
    rules += [
        (code in s.origins, f"trips.class_day_from_hour names {code}, which is not in origins")
        for code, _ in s.trips.class_day_from_hour
    ]
    counts = [name for name, hint in get_type_hints(KiwiSettings).items() if hint is int and name != "recheck_deals"]
    rules += [(getattr(kiwi, name) >= 1, f"kiwi.{name} must be at least 1") for name in counts]
    rules += [
        (kiwi.recheck_deals >= 0, "kiwi.recheck_deals must be at least 0"),
        (_BASE_URL.fullmatch(kiwi.base_url) is not None, "kiwi.base_url must start with https://"),
        (
            _HEADER_TEXT.fullmatch(kiwi.user_agent) is not None,
            "kiwi.user_agent must say who asks, in letters, digits and signs of ASCII",
        ),
        (s.state.fare_ttl_hours >= 1, "state.fare_ttl_hours must be at least 1"),
        (1 <= history.window_days <= _MAX_DAYS, f"history.window_days must be between 1 and {_MAX_DAYS}"),
        (history.min_baseline_days >= 1, "history.min_baseline_days must be at least 1"),
        (
            history.window_days > history.min_baseline_days,
            "history.window_days must be greater than history.min_baseline_days "
            "(the price of today is in the window, but not in the history it is compared with)",
        ),
        (1 <= history.sparkline_days <= 60, "history.sparkline_days must be between 1 and 60"),
        (s.scoring.clamp_pct > 0, "scoring.clamp_pct must be greater than 0"),
        (0 < alerts.min_drop_pct <= 100, "alerts.min_drop_pct must be greater than 0 and at most 100"),
        (alerts.cooldown_hours >= 0, "alerts.cooldown_hours must be at least 0"),
        (0 <= alerts.rearm_drop_pct <= 100, "alerts.rearm_drop_pct must be between 0 and 100"),
        (alerts.telegram_max_cards >= 1, "alerts.telegram_max_cards must be at least 1"),
        (
            0 <= alerts.ledger_retention_days <= _MAX_DAYS,
            f"alerts.ledger_retention_days must be between 0 and {_MAX_DAYS}",
        ),
        (
            alerts.ledger_retention_days * 24 >= alerts.cooldown_hours,
            "alerts.ledger_retention_days must cover alerts.cooldown_hours "
            "(an alert that is no longer stored holds nothing back)",
        ),
        (schedule.cadence_hours >= 1, "schedule.cadence_hours must be at least 1"),
        (
            0 <= schedule.tolerance_minutes < schedule.cadence_hours * 60,
            "schedule.tolerance_minutes must be at least 0 and less than cadence_hours * 60",
        ),
        (
            1 <= s.telemetry.max_runs <= 60,
            "telemetry.max_runs must be between 1 and 60 (the telemetry schema holds at most 60 runs)",
        ),
    ]
    for ok, message in rules:
        if not ok:
            raise ConfigError(message)


def settings_from_dict(raw: Mapping[str, Any], *, env: Mapping[str, str] | None = None) -> Settings:
    """Validate a settings mapping (the parsed YAML) and build the Settings; raises ConfigError."""
    env = os.environ if env is None else env
    if not isinstance(raw, Mapping):
        raise ConfigError("settings must be a mapping")
    version = raw.get("schema_version")
    if type(version) is not int or version != _SCHEMA_VERSION:
        raise ConfigError(f"schema_version must be {_SCHEMA_VERSION}, not {version!r}")
    for key in raw:
        if key not in _TOP_LEVEL_KEYS:
            raise ConfigError(f"unknown top-level key {key}")
    if "origins" not in raw:
        raise ConfigError("origins is required")
    if raw.get("calendar") is None:
        raise ConfigError("calendar is required")
    try:
        calendar = parse_calendar(raw["calendar"])
        trips = parse_trip_rules(raw.get("trips", {}))
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    origins = _origins(raw["origins"])
    settings = Settings(
        origins=origins,
        home_areas=_home_areas(raw.get("home_areas"), origins),
        search=_section(SearchSettings, raw.get("search"), "search"),
        calendar=calendar,
        trips=trips,
        kiwi=_section(KiwiSettings, raw.get("kiwi"), "kiwi"),
        state=_section(StateSettings, raw.get("state"), "state"),
        history=_section(HistorySettings, raw.get("history"), "history"),
        scoring=_section(ScoringSettings, raw.get("scoring"), "scoring"),
        alerts=_section(AlertSettings, raw.get("alerts"), "alerts"),
        schedule=_section(ScheduleSettings, raw.get("schedule"), "schedule"),
        telemetry=_section(TelemetrySettings, raw.get("telemetry"), "telemetry"),
        dashboard_url=_dashboard_url(raw.get("dashboard"), env),
        raw=dict(raw),
    )
    _check_rules(settings)
    return settings


def _deep_merge(base: Mapping[str, Any], over: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, Mapping) and isinstance(out.get(key), Mapping):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


class _Loader(yaml.SafeLoader):
    """SafeLoader that leaves dates as text, so that skywatch.trips reports an impossible one with its key, and that
    refuses a key that occurs twice: YAML would keep the second value and drop the first without a word."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen = set()
        for key, _ in node.value:
            if isinstance(key, yaml.ScalarNode):
                if key.value in seen:
                    raise yaml.constructor.ConstructorError(None, None, f"{key.value} occurs twice", key.start_mark)
                seen.add(key.value)
        return super().construct_mapping(node, deep)


_Loader.yaml_implicit_resolvers = {
    first: [(tag, pattern) for tag, pattern in resolvers if tag != "tag:yaml.org,2002:timestamp"]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def load_settings(
    path: Path | str | None = None,
    *,
    overrides: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
) -> Settings:
    """Load the settings file, deep-merge `overrides` into it and validate the result.

    Raises FileNotFoundError when the file is missing and ConfigError for every rule of §3.
    """
    p = SETTINGS_PATH if path is None else Path(path)
    try:
        raw = yaml.load(p.read_text(encoding="utf-8"), _Loader)  # a SafeLoader
    except (yaml.YAMLError, ValueError) as exc:
        raise ConfigError(f"{p} is not valid YAML: {exc}") from exc
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise ConfigError(f"{p} must hold a mapping of settings")
    if overrides:
        raw = _deep_merge(raw, overrides)
    return settings_from_dict(raw, env=env)


SECRET_ENV_VARS: tuple[str, ...] = (
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "RESEND_API_KEY",
    "RESEND_FROM",
    "ALERT_EMAIL_TO",
    "SMTP_HOST",
    "SMTP_PORT",
    "SMTP_USER",
    "SMTP_PASS",
    "SMTP_FROM",
)
PLAIN_ENV_VARS: tuple[str, ...] = (
    "SKYWATCH_DASHBOARD_URL",
    "SKYWATCH_ALLOW_LIVE",
    "GITHUB_ACTIONS",
    "RUNNER_ENVIRONMENT",
    "ACT",
    "GITHUB_OUTPUT",
)


def _env(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name)
    if value is None:
        return None
    value = value.strip()
    return value or None


@dataclass(frozen=True, slots=True)
class Secrets:
    """The alert secrets (§3.1). All optional; absence degrades gracefully."""

    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    resend_api_key: str | None = None
    resend_from: str = _DEFAULT_RESEND_FROM
    alert_email_to: str | None = None
    smtp_host: str | None = None
    smtp_port: int | None = None
    smtp_user: str | None = None
    smtp_pass: str | None = None
    smtp_from: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Secrets:
        """Read the names of SECRET_ENV_VARS; blank values count as missing."""
        env = os.environ if env is None else env
        port = _env(env, "SMTP_PORT")
        try:
            smtp_port = int(port) if port else None
        except ValueError:
            smtp_port = None
        return cls(
            telegram_bot_token=_env(env, "TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=_env(env, "TELEGRAM_CHAT_ID"),
            resend_api_key=_env(env, "RESEND_API_KEY"),
            resend_from=_env(env, "RESEND_FROM") or _DEFAULT_RESEND_FROM,
            alert_email_to=_env(env, "ALERT_EMAIL_TO"),
            smtp_host=_env(env, "SMTP_HOST"),
            smtp_port=smtp_port,
            smtp_user=_env(env, "SMTP_USER"),
            smtp_pass=_env(env, "SMTP_PASS"),
            smtp_from=_env(env, "SMTP_FROM"),
        )

    @property
    def has_telegram(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_id)

    @property
    def has_resend(self) -> bool:
        return bool(self.resend_api_key and self.alert_email_to)

    @property
    def has_smtp(self) -> bool:
        return bool(self.smtp_host and self.smtp_user and self.smtp_pass and self.alert_email_to)

    @property
    def has_email(self) -> bool:
        return self.has_resend or self.has_smtp

    def redacted(self) -> dict[str, str]:
        """{name: "set" | "missing"} for the names of SECRET_ENV_VARS, safe for logs."""
        values = {
            "TELEGRAM_BOT_TOKEN": self.telegram_bot_token,
            "TELEGRAM_CHAT_ID": self.telegram_chat_id,
            "RESEND_API_KEY": self.resend_api_key,
            "RESEND_FROM": None if self.resend_from == _DEFAULT_RESEND_FROM else self.resend_from,
            "ALERT_EMAIL_TO": self.alert_email_to,
            "SMTP_HOST": self.smtp_host,
            "SMTP_PORT": self.smtp_port,
            "SMTP_USER": self.smtp_user,
            "SMTP_PASS": self.smtp_pass,
            "SMTP_FROM": self.smtp_from,
        }
        return {name: "set" if values[name] else "missing" for name in SECRET_ENV_VARS}


def live_lookups_allowed(env: Mapping[str, str] | None = None) -> bool:
    """True on a GitHub-hosted runner without `act`, or with SKYWATCH_ALLOW_LIVE=1 (§5.7).

    The strings must match exactly; `ACT` closes the runner path whatever its value, even an empty one.
    """
    env = os.environ if env is None else env
    on_hosted_runner = (
        env.get("GITHUB_ACTIONS") == "true" and env.get("RUNNER_ENVIRONMENT") == "github-hosted" and "ACT" not in env
    )
    return on_hosted_runner or env.get("SKYWATCH_ALLOW_LIVE") == "1"
