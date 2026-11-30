"""Settings (config/settings.yaml) + secrets (env vars). ARCHITECTURE.md §3.

Every module receives a `Settings` and a `Secrets`; nothing else reads YAML or os.environ.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .paths import SETTINGS_PATH

WEEKDAYS = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")  # index == date.weekday()


class ConfigError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class FlexSettings:
    enabled: bool = True
    nights_min: int = 6
    nights_max: int = 7


@dataclass(frozen=True, slots=True)
class SearchSettings:
    currency: str = "usd"
    market: str = "us"
    trip_class: int = 0
    one_way: bool = False
    direct: bool = False
    max_stops: int | None = None
    blocked_carriers: tuple[str, ...] = ()
    horizon_days: int = 365
    min_lead_days: int = 1
    nights_min: int = 3
    nights_max: int = 5
    preferred_depart_weekdays: tuple[str, ...] = ("THU", "FRI")
    preferred_return_weekdays: tuple[str, ...] = ("SUN", "MON", "TUE")
    enforce_weekday_pattern: bool = False
    flex: FlexSettings = field(default_factory=FlexSettings)

    @property
    def depart_weekday_idx(self) -> frozenset[int]:
        return frozenset(WEEKDAYS.index(d) for d in self.preferred_depart_weekdays)

    @property
    def return_weekday_idx(self) -> frozenset[int]:
        return frozenset(WEEKDAYS.index(d) for d in self.preferred_return_weekdays)


@dataclass(frozen=True, slots=True)
class BulkSettings:
    endpoints: tuple[str, ...] = ("prices_for_dates", "get_latest_prices")
    limit: int = 1000
    max_pages: int = 2


@dataclass(frozen=True, slots=True)
class GapfillSettings:
    enabled: bool = True
    limit: int = 30
    max_requests_per_run: int = 360
    time_budget_seconds: float = 240
    miss_backoff_hours: tuple[float, ...] = (6, 12, 24, 48, 72)


@dataclass(frozen=True, slots=True)
class TravelpayoutsSettings:
    base_url: str = "https://api.travelpayouts.com"
    concurrency: int = 4
    requests_per_minute: int = 120
    timeout_seconds: float = 20
    max_retries: int = 4
    backoff_base_seconds: float = 1.0
    backoff_max_seconds: float = 30
    bulk: BulkSettings = field(default_factory=BulkSettings)
    gapfill: GapfillSettings = field(default_factory=GapfillSettings)


@dataclass(frozen=True, slots=True)
class SerpApiSettings:
    enabled: bool = True
    base_url: str = "https://serpapi.com/search.json"
    origins_per_run: int = 2
    daily_cap: int = 6
    monthly_cap: int = 180
    provider_monthly_limit: int = 250
    timeout_seconds: float = 60
    params: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class HistorySettings:
    window_days: int = 180
    min_baseline_days: int = 7
    sparkline_days: int = 60


@dataclass(frozen=True, slots=True)
class SnapshotSettings:
    ttl_hours: float = 72


@dataclass(frozen=True, slots=True)
class ScoringSettings:
    clamp_pct: float = 40


@dataclass(frozen=True, slots=True)
class AlertSettings:
    enabled: bool = True
    min_drop_pct: float = 20
    require_verified: bool = True
    include_flex: bool = False
    cooldown_hours: float = 72
    rearm_drop_pct: float = 5
    cooldown_scope: str = "route"  # route | route_dates
    telegram_max_cards: int = 5
    ledger_retention_days: int = 30


@dataclass(frozen=True, slots=True)
class ScheduleSettings:
    cron: str = "0 */6 * * *"
    cadence_hours: int = 6


@dataclass(frozen=True, slots=True)
class TelemetrySettings:
    max_runs: int = 60


@dataclass(frozen=True, slots=True)
class HealthSettings:
    degraded_below_success_pct: float = 90
    error_below_success_pct: float = 50


@dataclass(frozen=True, slots=True)
class Settings:
    origins: tuple[str, ...]
    search: SearchSettings
    travelpayouts: TravelpayoutsSettings
    serpapi: SerpApiSettings
    history: HistorySettings
    snapshots: SnapshotSettings
    scoring: ScoringSettings
    alerts: AlertSettings
    schedule: ScheduleSettings
    telemetry: TelemetrySettings
    health: HealthSettings
    dashboard_url: str | None = None  # resolved: env SKYWATCH_DASHBOARD_URL > settings.dashboard.url
    raw: Mapping[str, Any] = field(default_factory=dict)


def _sub(d: Mapping[str, Any] | None, key: str) -> dict[str, Any]:
    v = (d or {}).get(key) or {}
    if not isinstance(v, Mapping):
        raise ConfigError(f"settings.{key} must be a mapping")
    return dict(v)


def _deep_merge(base: dict[str, Any], over: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, Mapping) and isinstance(out.get(k), Mapping):
            out[k] = _deep_merge(dict(out[k]), v)
        else:
            out[k] = v
    return out


def _tuple_upper(v: Any) -> tuple[str, ...]:
    return tuple(str(x).upper() for x in (v or []))


def settings_from_dict(
    raw: Mapping[str, Any], *, env: Mapping[str, str] | None = None
) -> Settings:
    env = os.environ if env is None else env
    origins = _tuple_upper(raw.get("origins"))
    if not origins:
        raise ConfigError("settings.origins must list the monitored airports")

    s = _sub(raw, "search")
    flex = FlexSettings(**_sub(s, "flex")) if "flex" in s else FlexSettings()
    s.pop("flex", None)
    for k in ("blocked_carriers", "preferred_depart_weekdays", "preferred_return_weekdays"):
        if k in s:
            s[k] = _tuple_upper(s[k])
    search = SearchSettings(**s, flex=flex)
    for d in (*search.preferred_depart_weekdays, *search.preferred_return_weekdays):
        if d not in WEEKDAYS:
            raise ConfigError(f"unknown weekday {d!r}; use {WEEKDAYS}")
    if not (1 <= search.nights_min <= search.nights_max):
        raise ConfigError("search.nights_min/nights_max invalid")

    t = _sub(raw, "travelpayouts")
    bulk = _sub(t, "bulk")
    if "endpoints" in bulk:
        bulk["endpoints"] = tuple(bulk["endpoints"])
    gap = _sub(t, "gapfill")
    if "miss_backoff_hours" in gap:
        gap["miss_backoff_hours"] = tuple(float(x) for x in gap["miss_backoff_hours"])
    t.pop("bulk", None)
    t.pop("gapfill", None)
    travelpayouts = TravelpayoutsSettings(**t, bulk=BulkSettings(**bulk), gapfill=GapfillSettings(**gap))

    sp = _sub(raw, "serpapi")
    serpapi = SerpApiSettings(**{**sp, "params": dict(sp.get("params") or {})})

    dashboard_url = env.get("SKYWATCH_DASHBOARD_URL") or _sub(raw, "dashboard").get("url") or None

    return Settings(
        origins=origins,
        search=search,
        travelpayouts=travelpayouts,
        serpapi=serpapi,
        history=HistorySettings(**_sub(raw, "history")),
        snapshots=SnapshotSettings(**_sub(raw, "snapshots")),
        scoring=ScoringSettings(**_sub(raw, "scoring")),
        alerts=AlertSettings(**_sub(raw, "alerts")),
        schedule=ScheduleSettings(**_sub(raw, "schedule")),
        telemetry=TelemetrySettings(**_sub(raw, "telemetry")),
        health=HealthSettings(**_sub(raw, "health")),
        dashboard_url=dashboard_url,
        raw=dict(raw),
    )


def load_settings(
    path: Path | str | None = None,
    *,
    overrides: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
) -> Settings:
    """Load settings.yaml, deep-merge optional overrides (used by tests), resolve env-driven values."""
    p = Path(path) if path else SETTINGS_PATH
    with p.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    if overrides:
        raw = _deep_merge(raw, overrides)
    return settings_from_dict(raw, env=env)


def _env(env: Mapping[str, str], name: str) -> str | None:
    v = env.get(name)
    if v is None:
        return None
    v = v.strip()
    return v or None


@dataclass(frozen=True, slots=True)
class Secrets:
    """All secrets are optional; absence degrades gracefully (ARCHITECTURE.md §3.2)."""

    travelpayouts_token: str | None = None
    serpapi_key: str | None = None
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    resend_api_key: str | None = None
    resend_from: str = "SkyWatch <onboarding@resend.dev>"
    alert_email_to: str | None = None
    smtp_host: str | None = None
    smtp_port: int | None = None
    smtp_user: str | None = None
    smtp_pass: str | None = None
    smtp_from: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Secrets:
        env = os.environ if env is None else env
        port = _env(env, "SMTP_PORT")
        try:
            smtp_port = int(port) if port else None
        except ValueError:
            smtp_port = None
        return cls(
            travelpayouts_token=_env(env, "TRAVELPAYOUTS_TOKEN"),
            serpapi_key=_env(env, "SERPAPI_KEY"),
            telegram_bot_token=_env(env, "TELEGRAM_BOT_TOKEN"),
            telegram_chat_id=_env(env, "TELEGRAM_CHAT_ID"),
            resend_api_key=_env(env, "RESEND_API_KEY"),
            resend_from=_env(env, "RESEND_FROM") or "SkyWatch <onboarding@resend.dev>",
            alert_email_to=_env(env, "ALERT_EMAIL_TO"),
            smtp_host=_env(env, "SMTP_HOST"),
            smtp_port=smtp_port,
            smtp_user=_env(env, "SMTP_USER"),
            smtp_pass=_env(env, "SMTP_PASS"),
            smtp_from=_env(env, "SMTP_FROM"),
        )

    @property
    def has_travelpayouts(self) -> bool:
        return bool(self.travelpayouts_token)

    @property
    def has_serpapi(self) -> bool:
        return bool(self.serpapi_key)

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
        """Presence map safe for logs: {'TRAVELPAYOUTS_TOKEN': 'set'|'missing', ...}."""
        pairs = {
            "TRAVELPAYOUTS_TOKEN": self.travelpayouts_token,
            "SERPAPI_KEY": self.serpapi_key,
            "TELEGRAM_BOT_TOKEN": self.telegram_bot_token,
            "TELEGRAM_CHAT_ID": self.telegram_chat_id,
            "RESEND_API_KEY": self.resend_api_key,
            "ALERT_EMAIL_TO": self.alert_email_to,
            "SMTP_HOST": self.smtp_host,
            "SMTP_USER": self.smtp_user,
            "SMTP_PASS": self.smtp_pass,
        }
        return {k: ("set" if v else "missing") for k, v in pairs.items()}
