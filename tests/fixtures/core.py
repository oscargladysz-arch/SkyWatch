"""Shared test helpers that need no engine: the small catalog, settings, trips, offers and the store
(ARCHITECTURE.md §14).

Import as ``from tests.fixtures.core import ...``. ``tests/fixtures/engine/factory.py`` re-exports them for the tests of
the engine and of everything after it. Tests never read the clock.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from skywatch.catalog import Catalog, catalog_from_dict
from skywatch.config import Settings, load_settings
from skywatch.history.offers import OfferStore
from skywatch.models import Bags, Flight, Offer
from skywatch.paths import ORIGINS_PATH
from skywatch.timeutil import iso_utc
from skywatch.trips import Trip, TripContext, trip_universe

TODAY = date(2026, 12, 8)  # the reference date for dates and options
NOW = datetime(2027, 1, 20, 16, 17, 12, tzinfo=UTC)  # the reference run
RUN_AT = iso_utc(NOW)  # "2027-01-20T16:17:12Z"
RUN_DAY = NOW.date().isoformat()  # "2027-01-20"

# What `load_settings()` reads in every test (tests/conftest.py). The owner's file is `skywatch.paths.SETTINGS_PATH`.
TEST_SETTINGS_PATH = Path(__file__).with_name("settings.yaml")

_MONACO_NOTE = (
    "Monaco has no airport; its nearest commercial gateway is Nice Côte d'Azur (NCE), France, about 30 km by road."
)
_NICE_NOTE = "Gateway for Monaco: Nice Côte d'Azur Airport, France, about 30 km from Monaco."


def _city(
    code: str,
    name: str,
    lat: float,
    lon: float,
    airports: list[str],
    located_in_iso2: str,
    tz: str,
    gateway_note: str | None = None,
) -> dict[str, Any]:
    return {
        "airports": airports,
        "code": code,
        "gateway_note": gateway_note,
        "is_gateway": gateway_note is not None,
        "lat": lat,
        "located_in_iso2": located_in_iso2,
        "lon": lon,
        "name": name,
        "tz": tz,
    }


def _nation(
    iso2: str,
    name: str,
    region: str,
    continent: str,
    centroid: tuple[float, float],
    city: dict[str, Any],
    gateway_note: str | None = None,
) -> dict[str, Any]:
    return {
        "centroid": {"lat": centroid[0], "lon": centroid[1]},
        "cities": [city],
        "continent": continent,
        "gateway_note": gateway_note,
        "is_gateway": gateway_note is not None,
        "iso2": iso2,
        "name": name,
        "region": region,
        "restricted": False,
        "restriction_note": None,
    }


def small_catalog_doc(second_city: bool = False) -> dict[str, Any]:
    """A targets.json document with five nations of the real catalog, one city each, and the six real origins.

    The nations keep the master order and the values of config/targets.json. Their cities cover every role:
    - Peru, `LIM` (401 minutes from the nearest origin): `break_8` and `break_11`.
    - Tuvalu, `FUN` (808 minutes): `break_11` only, and one of the cities of `kiwi.self_transfer`.
    - Iceland, `REK` (304 minutes), airports `KEF` and `RKV`: all three trip types.
    - Monaco, the gateway city `NCE` in France (451 minutes): `break_8` and `break_11`.
    - Japan, `TYO` (747 minutes), airports `HND` and `NRT`: `break_11` only.

    With `second_city=True` Peru gets a second city, the made-up `PE2` with the coordinates of `LIM` and the
    made-up airport `PE2`, for the tests of the city rank.
    """
    lima = _city("LIM", "Lima", -12.0464, -77.0428, ["LIM"], "PE", "America/Lima")
    funafuti = _city("FUN", "Funafuti", -8.5167, 179.2083, ["FUN"], "TV", "Pacific/Funafuti")
    reykjavik = _city("REK", "Reykjavik", 64.1466, -21.9426, ["KEF", "RKV"], "IS", "Atlantic/Reykjavik")
    nice = _city("NCE", "Nice", 43.7102, 7.262, ["NCE"], "FR", "Europe/Paris", gateway_note=_NICE_NOTE)
    tokyo = _city("TYO", "Tokyo", 35.6762, 139.6503, ["HND", "NRT"], "JP", "Asia/Tokyo")
    peru = _nation("PE", "Peru", "South America", "Americas", (-9.19, -75.0152), lima)
    if second_city:
        peru["cities"].append(_city("PE2", "Peru 2", lima["lat"], lima["lon"], ["PE2"], "PE", "America/Lima"))
    return {
        "schema_version": 1,
        "source": {"reference": "fallback", "reference_digest": "sha256:test"},
        "origins": json.loads(ORIGINS_PATH.read_text(encoding="utf-8"))["origins"],
        "nations": [
            peru,
            _nation("TV", "Tuvalu", "Oceania", "Oceania", (-8.5211, 179.1983), funafuti),
            _nation("IS", "Iceland", "Europe", "Europe", (64.9631, -19.0208), reykjavik),
            _nation("MC", "Monaco", "Europe", "Europe", (43.7384, 7.4246), nice, gateway_note=_MONACO_NOTE),
            _nation("JP", "Japan", "East Asia", "Asia", (36.2048, 138.2529), tokyo),
        ],
    }


def small_catalog(second_city: bool = False) -> Catalog:
    """The catalog of small_catalog_doc."""
    return catalog_from_dict(small_catalog_doc(second_city))


def make_settings(overrides: Mapping[str, Any] | None = None) -> Settings:
    """The settings of the tests with `overrides` merged deep into them, isolated from the environment."""
    return load_settings(overrides=overrides, env={})


def make_ctx(today: date = TODAY, settings: Settings | None = None) -> TripContext:
    """The trip rules of `settings` (those of the tests by default) on one day."""
    return TripContext.from_settings(settings or make_settings(), today)


def make_trip(key: str, *, catalog: Catalog | None = None, ctx: TripContext | None = None) -> Trip:
    """The trip with this key from the trip universe of `catalog` on `ctx`.

    The defaults are the small catalog and the settings of the tests on TODAY. Raises KeyError when the universe
    has no such trip: the city is not in the catalog or not eligible for the trip type, or the slot is not
    active on that day.
    """
    universe = trip_universe(small_catalog() if catalog is None else catalog, make_ctx() if ctx is None else ctx)
    for trip in universe:
        if trip.key == key:
            return trip
    raise KeyError(f"{key} is not in the trip universe")


def make_flight(
    origin: str,
    dest: str,
    departs: str,
    arrives: str,
    minutes: int,
    stops: Iterable[str] = (),
    airlines: Iterable[str] = ("Icelandair",),
) -> Flight:
    """One direction, with its local times as `YYYY-MM-DDTHH:MM`."""
    return Flight(origin, dest, departs, arrives, minutes, tuple(stops), tuple(airlines))


def make_offer(
    price: int = 460,
    depart: str = "2027-04-08",
    back: str = "2027-04-11",
    *,
    origin: str = "JFK",
    dest: str = "KEF",
    home: str | None = None,
    leave_from: str | None = None,
    out_times: tuple[str, str, int] = ("23:10", "08:55", 1),
    back_times: tuple[str, str, int] = ("19:50", "22:05", 0),
    minutes: tuple[int, int] = (345, 375),
    stops: tuple[Iterable[str], Iterable[str]] = ((), ()),
    airlines: tuple[Iterable[str], Iterable[str]] = (("Icelandair",), ("Icelandair",)),
    bags: Bags | None = Bags(1, 1, 0),  # noqa: B008 (frozen)
    link: str | None = None,
) -> Offer:
    """A round trip that leaves home on `depart` and is back home on `back`. The defaults are real flights: New York
    to Reykjavik and back on a long weekend.

    `home` is where it ends (by default where it starts) and `leave_from` where the flight home starts (by default
    where the flight out ends). `out_times` and `back_times` are (take-off, landing, days from the one to the
    other), all local, so `back_times=("23:30", "06:10", 1)` is a flight home that takes off the day before `back`.
    """
    landed = date.fromisoformat(depart) + timedelta(days=out_times[2])
    left = date.fromisoformat(back) - timedelta(days=back_times[2])
    return Offer(
        price_usd=price,
        outbound=make_flight(
            origin, dest, f"{depart}T{out_times[0]}", f"{landed}T{out_times[1]}", minutes[0], stops[0], airlines[0]
        ),
        inbound=make_flight(
            leave_from or dest,
            home or origin,
            f"{left}T{back_times[0]}",
            f"{back}T{back_times[1]}",
            minutes[1],
            stops[1],
            airlines[1],
        ),
        bags=bags,
        link=link,
    )


def make_store(*attempts: tuple[Trip, str, Iterable[Offer] | None]) -> OfferStore:
    """A store after these attempts, in this order: (trip, start of the run, the offers of its answer).

    None instead of offers is an attempt that got no answer.
    """
    store = OfferStore()
    for trip, at, offers in attempts:
        if offers is None:
            store.put_failure(trip, at)
        else:
            store.put_answer(trip, offers, at)
    return store
