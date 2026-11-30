"""Shared builders for Agent 2's engine/alert/export tests (offline, deterministic).

Import as ``from tests.fixtures.engine.factory import ...``.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from skywatch.catalog import Catalog, catalog_from_dict
from skywatch.config import Settings, load_settings
from skywatch.links import google_flights_link
from skywatch.models import Fare
from skywatch.paths import ORIGINS_PATH
from skywatch.timeutil import iso_utc

FIXTURE_DIR = Path(__file__).resolve().parent
ORIGINS = ("EWR", "JFK", "PHL", "IAD", "BWI", "DCA")
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)

AIRLINES = {"TP": "TAP Air Portugal", "IB": "Iberia", "AF": "Air France", "JL": "Japan Airlines", "LA": "LATAM"}


def small_catalog_doc() -> dict[str, Any]:
    """A targets.json-shaped document: 6 nations incl. a gateway microstate and a restricted nation."""
    origins = json.loads(ORIGINS_PATH.read_text(encoding="utf-8"))["origins"]

    def city(code: str, name: str, lat: float, lon: float, airports: list[str], **extra: Any) -> dict[str, Any]:
        return {"code": code, "name": name, "lat": lat, "lon": lon, "airports": airports, "tz": None, **extra}

    def nation(iso2: str, name: str, region: str, continent: str, lat: float, lon: float, cities: list, **extra: Any):
        return {
            "iso2": iso2, "name": name, "region": region, "continent": continent,
            "centroid": {"lat": lat, "lon": lon}, "is_gateway": False, "gateway_note": None,
            "restricted": False, "restriction_note": None, "cities": cities, **extra,
        }

    return {
        "schema_version": 1,
        "source": {"reference": "fallback", "reference_digest": "sha256:test"},
        "origins": origins,
        "nations": [
            nation("ES", "Spain", "Europe", "Europe", 40.4, -3.7, [
                city("MAD", "Madrid", 40.4168, -3.7038, ["MAD"]),
                city("BCN", "Barcelona", 41.3874, 2.1686, ["BCN"]),
            ]),
            nation("FR", "France", "Europe", "Europe", 46.6, 1.9, [
                city("PAR", "Paris", 48.8566, 2.3522, ["CDG", "ORY"]),
            ]),
            nation("MC", "Monaco", "Europe", "Europe", 43.73, 7.42, [
                city("NCE", "Nice", 43.7102, 7.262, ["NCE"], is_gateway=True,
                     gateway_note="Monaco has no airport; nearest gateway is Nice (NCE), France.", located_in_iso2="FR"),
            ], is_gateway=True, gateway_note="Monaco has no airport; nearest gateway is Nice (NCE), France."),
            nation("JP", "Japan", "East Asia", "Asia", 36.2, 138.25, [
                city("TYO", "Tokyo", 35.6762, 139.6503, ["NRT", "HND"]),
            ]),
            nation("BR", "Brazil", "South America", "Americas", -14.2, -51.9, [
                city("SAO", "Sao Paulo", -23.5505, -46.6333, ["GRU", "CGH"]),
            ]),
            nation("KP", "North Korea", "East Asia", "Asia", 40.3, 127.5, [
                city("FNJ", "Pyongyang", 39.0392, 125.7625, ["FNJ"]),
            ], restricted=True, restriction_note="Travel by US citizens is prohibited."),
        ],
    }


def small_catalog() -> Catalog:
    return catalog_from_dict(small_catalog_doc(), dict(AIRLINES))


def make_settings(overrides: dict[str, Any] | None = None) -> Settings:
    """settings.yaml + overrides, isolated from the real environment (no dashboard env leakage)."""
    return load_settings(overrides=overrides, env={})


def make_fare(
    origin: str,
    city: str,
    price: int,
    *,
    observed: datetime = NOW,
    depart: str | date | None = None,
    nights: int = 4,
    window: str | None = None,
    source: str = "mock",
    airline: str | None = "TP",
    stops: int | None = 1,
    **extra: Any,
) -> Fare:
    """A normalized Fare; departs 30 days after ``observed`` unless ``depart`` is given."""
    dep = date.fromisoformat(depart) if isinstance(depart, str) else (depart or (observed.date() + timedelta(days=30)))
    ret = dep + timedelta(days=nights)
    if window is None:
        window = "strict" if 3 <= nights <= 5 else "flex"
    dest_airport = extra.pop("dest_airport", None)
    return Fare(
        origin=origin,
        city=city,
        price_usd=int(price),
        depart_date=dep.isoformat(),
        return_date=ret.isoformat(),
        nights=nights,
        window=window,  # type: ignore[arg-type]
        source=source,  # type: ignore[arg-type]
        observed_at=iso_utc(observed),
        google_flights_link=google_flights_link(origin, dest_airport or city, dep.isoformat(), ret.isoformat()),
        dest_airport=dest_airport,
        airline=airline,
        stops=stops,
        **extra,
    )


def make_scored(
    key: str,
    price: int,
    *,
    median: float | None = 1000.0,
    status: str = "VERIFIED",
    fresh: bool = True,
    iso2: str = "ES",
    sample_days: int = 10,
    **fare_kwargs: Any,
):
    """A ScoredRoute with a fare scored against ``median`` (scores only when VERIFIED)."""
    from skywatch.colors import score_color
    from skywatch.engine import ScoredRoute
    from skywatch.scoring import classify_tier, compute_drop_pct, deal_score

    origin, city = key.split("-")
    fare = make_fare(origin, city, price, **fare_kwargs)
    verified = status == "VERIFIED" and median is not None
    drop = compute_drop_pct(median, price) if verified else None
    score = deal_score(drop) if drop is not None else None
    baseline = (
        {"median": float(median), "p25": float(median), "min": int(median), "max": int(median), "sample_days": sample_days}
        if median is not None
        else None
    )
    return ScoredRoute(
        key=key, origin=origin, city=city, iso2=iso2, status=status, fare=fare, fresh=fresh,  # type: ignore[arg-type]
        baseline=baseline, sample_days=sample_days if median is not None else 0, drop_pct=drop, deal_score=score,
        tier=classify_tier(drop) if drop is not None else None, color=score_color(score) if score is not None else None,
        provisional_value_score=50.0, provisional_color=score_color(50.0), series={},
    )


class FakeNotifier:
    """Records dispatch calls and returns fixed statuses (default: Telegram sent)."""

    def __init__(self, statuses: dict[str, str] | None = None, *, raises: bool = False) -> None:
        self.statuses = statuses if statuses is not None else {"telegram": "sent", "email": "not_configured"}
        self.raises = raises
        self.calls: list[tuple[list[Any], dict[str, Any]]] = []

    def dispatch(self, deals: list[Any], context: dict[str, Any]) -> dict[str, str]:
        self.calls.append((list(deals), dict(context)))
        if self.raises:
            raise RuntimeError("boom")
        return dict(self.statuses)

    @property
    def sent_keys(self) -> list[list[str]]:
        return [[d.key for d in deals] for deals, _ in self.calls]


def telemetry_doc_fixture() -> dict[str, Any]:
    """A complete TelemetryDoc (§9.3) used to test the exporter and the telemetry schema."""
    return json.loads((FIXTURE_DIR / "telemetry_doc.json").read_text(encoding="utf-8"))


SCENARIO_START = datetime(2026, 11, 1, 0, 0, tzinfo=UTC)


def small_scenario(data_dir: Path, *, settings: Settings | None = None, catalog: Catalog | None = None):
    """8 days through the real engine on the small catalog; returns the day-8 EngineResult.

    Day 8: JFK-BCN verified STEAL (fresh), EWR-BCN / EWR-NCE verified TYPICAL, PHL-PAR verified but
    carried forward, JFK-TYO warming (first sighting), PHL-MAD flex-only warming; BR and KP have no fares.
    """
    from skywatch.config import Secrets
    from skywatch.engine import process_run
    from skywatch.models import IngestResult

    settings = settings or make_settings()
    catalog = catalog or small_catalog()

    def run(day: int, fares: list[Fare]):
        return process_run(
            settings, Secrets(), catalog, IngestResult(fares=fares), data_dir=data_dir,
            now=SCENARIO_START + timedelta(days=day), telemetry=None, send_alerts=True, persist=True,
            mode="live", notifier=FakeNotifier(),
        )

    for d in range(7):
        obs = SCENARIO_START + timedelta(days=d)
        prices = {"JFK-BCN": 1000, "EWR-BCN": 1000, "EWR-NCE": 800, "PHL-PAR": 700}
        run(d, [make_fare(*k.split("-"), p, observed=obs) for k, p in prices.items()])
    obs = SCENARIO_START + timedelta(days=7)
    return run(7, [
        make_fare("JFK", "BCN", 700, observed=obs, airline="TP", stops=0, dest_airport="BCN",
                  aviasales_link="https://www.aviasales.com/search/JFK0812BCN12121", found_at="2026-11-07T22:10:00Z"),
        make_fare("EWR", "BCN", 980, observed=obs),
        make_fare("EWR", "NCE", 820, observed=obs),
        make_fare("JFK", "TYO", 1200, observed=obs),
        make_fare("PHL", "MAD", 650, observed=obs, nights=7),
    ])


def no_data_route(key: str, iso2: str):
    from skywatch.engine import ScoredRoute

    origin, city = key.split("-")
    return ScoredRoute(
        key=key, origin=origin, city=city, iso2=iso2, status="NO_DATA", fare=None, fresh=False, baseline=None,
        sample_days=0, drop_pct=None, deal_score=None, tier=None, color=None, provisional_value_score=None,
        provisional_color=None, series={},
    )


def synthetic_result(catalog: Catalog, *, fill: float, run_day: str = "2026-11-29", history_days: int = 60,
                     settings: Settings | None = None):
    """Fast synthetic EngineResult: ``fill`` share of routes VERIFIED with a fare and a full history."""
    from skywatch.colors import score_color
    from skywatch.engine import EngineResult, ScoredRoute, baseline_maturity_pct, compute_airport_routes, compute_coverage
    from skywatch.scoring import classify_tier, compute_drop_pct, deal_score

    settings = settings or make_settings()
    end = date.fromisoformat(run_day)
    observed = datetime.fromisoformat(f"{run_day}T00:00:00+00:00")
    routes = {}
    for i, (key, origin, city) in enumerate(catalog.iter_routes()):
        if (i * 7919) % 1000 >= fill * 1000:
            routes[key] = no_data_route(key, city.iso2)
            continue
        price = 350 + (i * 37) % 1400
        series = {(end - timedelta(days=d)).isoformat(): price + (d * 13) % 90 for d in range(history_days)}
        fare = make_fare(
            origin.iata, city.code, price, observed=observed, dest_airport=city.airports[0], airline="TP", stops=1,
            duration_minutes=845, found_at="2026-11-28T21:14:09Z", weekday_match=True,
            aviasales_link=f"https://www.aviasales.com/search/{origin.iata}2812{city.airports[0]}02011?t=TP17647200001764730800000845JFKLIS",
        )
        median = float(price + 45)
        drop = compute_drop_pct(median, price)
        score = deal_score(drop)
        routes[key] = ScoredRoute(
            key=key, origin=origin.iata, city=city.code, iso2=city.iso2, status="VERIFIED", fare=fare, fresh=True,
            baseline={"median": median, "p25": median - 20.5, "min": price, "max": price + 89, "sample_days": history_days - 1},
            sample_days=history_days - 1, drop_pct=drop, deal_score=score, tier=classify_tier(drop),
            color=score_color(score), provisional_value_score=63.7, provisional_color=score_color(63.7), series=series,
        )
    coverage = compute_coverage(settings, catalog, routes)
    return EngineResult(
        routes=routes, deals=[], alerts_sent=0, alert_channels={"telegram": "disabled", "email": "disabled"},
        coverage=coverage, baseline_maturity_pct=baseline_maturity_pct(coverage), routes_updated=0,
        airport_routes=compute_airport_routes(settings, routes), run_day=run_day,
    )
