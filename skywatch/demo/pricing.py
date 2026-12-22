"""Synthetic round trips and their prices, for the fake source and the replayed demo (ARCHITECTURE.md §13).

``round_trips`` lists what the fake source has for one search, the cheapest first. A price in USD is the product of
two parts:

- What does not change from day to day: 170 USD plus 0.072 USD per km from the nearest home airport, times a factor
  for the region, a premium for remote islands and a drawn factor for the city; a season curve over the departure
  date (highest in mid-July, with a premium over Christmas and New Year); the weekdays of both flights; and a drawn
  spread per pair of dates and home area.
- ``day_factor``, what the day of observation adds: a slow drift of 2 to 8% over six to ten weeks, noise of about
  2.5% that is drawn again every week, and on most cities now and then a sale of 15 to 40% off for some days. It is
  the same for all trips of a city that are about equally long, so a sale shows in all dates of a trip.

A pair of dates has one offer per home area and, now and then, a cheaper one that comes back into another home area,
as the real source has them. Remote islands have flights on some weekdays only.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
from typing import TYPE_CHECKING, Literal

from ..trips import nearest_origin_km
from .draw import normal, unit
from .flights import Legs, flight

if TYPE_CHECKING:
    from ..catalog import City, Origin

Length = Literal["short", "medium", "long"]

_REGION_MULTIPLIER: dict[str, float] = {
    "South America": 1.05,
    "Central America": 1.00,
    "Caribbean": 1.15,
    "Oceania": 1.12,
    "Europe": 1.00,
    "Middle East & Caucasus": 1.05,
    "Central Asia": 1.25,
    "South Asia": 1.05,
    "East Asia": 1.00,
    "Southeast Asia": 1.00,
    "North Africa": 1.10,
    "West Africa": 1.35,
    "Central Africa": 1.45,
    "East Africa": 1.30,
    "Southern Africa": 1.25,
}

# Remote Pacific microstates: thin service, very expensive per km, flights on two to four weekdays.
_PACIFIC_MICROSTATES: frozenset[str] = frozenset({"KI", "TV", "NR", "MH", "FM", "PW", "SB", "VU", "WS", "TO"})
# Other remote islands: a smaller premium, flights on four to six weekdays.
_REMOTE_ISLANDS: frozenset[str] = frozenset({"FJ", "TL", "KM", "ST", "SC", "MU", "MV", "CV", "MG"})

# Price factors by weekday, Monday first.
_DEPART_WEEKDAY: tuple[float, ...] = (1.00, 0.95, 0.95, 1.04, 1.06, 1.00, 1.03)
_RETURN_WEEKDAY: tuple[float, ...] = (1.02, 0.97, 0.97, 1.00, 1.02, 0.99, 1.04)

_NONSTOP_FACTOR = 1.05
_OTHER_AREA_SHARE = 0.15  # pairs of dates with an offer that comes back into another home area
_OTHER_AREA_FACTOR = 0.94
_SALE_PRONE_SHARE = 0.8  # trips that have sales at all
_SALE_CHANCE = 0.7  # blocks of a sale-prone trip that start a sale
_SALE_BLOCK_DAYS = 14  # each block of observation days starts at most one sale of a trip
_KEPT = 45  # offers kept per search: day_factor reorders trips of different lengths, and an answer holds 15


@dataclass(frozen=True, slots=True)
class RoundTrip:
    price: float  # USD without day_factor
    length: Length
    outbound: Legs
    inbound: Legs


@dataclass(frozen=True, slots=True)
class Query:
    """What one search asks for."""

    origins: tuple[str, ...]
    airports: tuple[str, ...]  # of the city
    depart_from: date
    depart_to: date
    return_from: date | None  # take-off of the flight home
    return_to: date | None
    nights_min: int  # nights at the destination
    nights_max: int
    depart_weekdays: frozenset[int] | None  # date.weekday()
    return_weekdays: frozenset[int] | None
    max_minutes: int | None  # of either direction
    depart_hour_from: int  # the flight out takes off at this local hour or later
    return_hour_to: int  # the flight home takes off at this local hour or earlier


def base_fare(city: City, region: str, *, km: float, seed: int) -> float:
    """The usual price of a round trip to the city, before the calendar and the day of observation."""
    factor = 0.90 + 0.22 * unit(seed, "base", city.code)
    return (170.0 + 0.072 * km) * _REGION_MULTIPLIER[region] * _remote_premium(city.iso2) * factor


@lru_cache(maxsize=20_000)
def round_trips(
    city: City, region: str, homes: tuple[Origin, ...], areas: tuple[tuple[str, ...], ...], query: Query, seed: int, *, easy: bool
) -> tuple[RoundTrip, ...]:
    """The cheapest offers of a search, the cheapest first, before day_factor.

    With ``easy`` every pair of dates has an offer, every offer comes back into its home area, and all flights are
    nonstop and take the minimum travel time.
    """
    km = nearest_origin_km(city.lat, city.lon, homes)
    base = base_fare(city, region, km=km, seed=seed)
    asked = [[home for home in homes if home.iata in area and home.iata in query.origins] for area in areas]
    choices = [choice for choice in asked if choice]
    found: list[RoundTrip] = []

    def add(depart: date, ret: date, there: list[Origin], back: list[Origin], factor: float) -> None:
        out = flight(city, region, _pick(there, seed, city, depart), "out", depart, seed, easy=easy)
        home = flight(city, region, _pick(back, seed, city, ret), "back", ret, seed, easy=easy)
        if out[-1].dest not in query.airports or home[0].origin not in query.airports:
            return
        nights = (ret - out[-1].arrives.date()).days
        if not query.nights_min <= nights <= query.nights_max:
            return
        if query.max_minutes is not None and max(_minutes(out), _minutes(home)) > query.max_minutes:
            return
        if out[0].departs.hour < query.depart_hour_from or home[0].departs.hour > query.return_hour_to:
            return
        price = base * _calendar_factor(depart, ret) * factor
        for legs in (out, home):
            price *= _NONSTOP_FACTOR if len(legs) == 1 else 1.0
        found.append(RoundTrip(price, _length((home[-1].arrives.date() - depart).days + 1), out, home))

    for depart, ret in _pairs(query):
        if not easy and not (_flies(city, depart, seed) and _flies(city, ret, seed)):
            continue
        for index, choice in enumerate(choices):
            spread = 1.0 + 0.04 * _clip(normal(seed, "pair", city.code, depart, ret, index), -2.5, 2.5)
            add(depart, ret, choice, choice, spread)
        if len(choices) > 1 and not easy and unit(seed, "other area", city.code, depart, ret) < _OTHER_AREA_SHARE:
            there, back = sorted(choices, key=lambda choice: unit(seed, "other", city.code, depart, ret, choice[0].iata))[:2]
            add(depart, ret, there, back, _OTHER_AREA_FACTOR)
    found.sort(key=lambda trip: (trip.price, trip.outbound[0].departs, trip.inbound[0].departs))
    return tuple(found[:_KEPT])


def day_factor(city: City, length: Length, observed: date, seed: int) -> float:
    """What the day of observation does to the prices of a city for trips of this length."""
    key = (seed, city.code, length)
    return _drift(key, observed) * _weekly_noise(key, observed) * _sale_factor(key, observed)


def _pairs(query: Query) -> Iterator[tuple[date, date]]:
    """The pairs of take-off days that a search can mean; the nights are checked with the real arrival."""
    for offset in range((query.depart_to - query.depart_from).days + 1):
        depart = query.depart_from + timedelta(days=offset)
        if query.depart_weekdays is not None and depart.weekday() not in query.depart_weekdays:
            continue
        for days in range(query.nights_min, query.nights_max + 3):  # up to two days pass on the way there
            ret = depart + timedelta(days=days)
            if query.return_from is not None and ret < query.return_from:
                continue
            if query.return_to is not None and ret > query.return_to:
                break
            if query.return_weekdays is None or ret.weekday() in query.return_weekdays:
                yield depart, ret


def _pick(choice: list[Origin], seed: int, city: City, day: date) -> Origin:
    """The home airport of an area that is used on one day."""
    return choice[int(len(choice) * unit(seed, "home", city.code, day))]


def _minutes(legs: Legs) -> int:
    return round((legs[-1].arrives.timestamp() - legs[0].departs.timestamp()) / 60)


def _length(days: int) -> Length:
    return "short" if days < 8 else "medium" if days < 11 else "long"


def _remote_premium(iso2: str) -> float:
    if iso2 in _PACIFIC_MICROSTATES:
        return 1.75
    if iso2 in _REMOTE_ISLANDS:
        return 1.25
    return 1.0


def _flies(city: City, day: date, seed: int) -> bool:
    """Whether the city has a flight on the weekday of ``day``. Only remote islands skip weekdays."""
    if city.iso2 in _PACIFIC_MICROSTATES:
        weekly = 2 + int(3 * unit(seed, "flights-a-week", city.code))
    elif city.iso2 in _REMOTE_ISLANDS:
        weekly = 4 + int(3 * unit(seed, "flights-a-week", city.code))
    else:
        return True
    weekdays = sorted(range(7), key=lambda weekday: unit(seed, "flight-weekday", city.code, weekday))
    return day.weekday() in weekdays[:weekly]


def _calendar_factor(depart: date, ret: date) -> float:
    """Season and weekdays."""
    season = 1.0 + 0.08 * math.cos(2.0 * math.pi * (depart.timetuple().tm_yday - 196) / 365.25)
    if (depart.month, depart.day) >= (12, 18) or (depart.month, depart.day) <= (1, 3):
        season *= 1.12
    return season * _DEPART_WEEKDAY[depart.weekday()] * _RETURN_WEEKDAY[ret.weekday()]


def _drift(key: tuple[object, ...], observed: date) -> float:
    """A slow wave of 2 to 8% with a period of six to ten weeks."""
    amplitude = 0.02 + 0.06 * unit(*key, "drift-amplitude")
    period = 42.0 + 28.0 * unit(*key, "drift-period")
    phase = 2.0 * math.pi * unit(*key, "drift-phase")
    return 1.0 + amplitude * math.sin(2.0 * math.pi * observed.toordinal() / period + phase)


def _weekly_noise(key: tuple[object, ...], observed: date) -> float:
    """Noise of about 2.5%, at most 6%, drawn again in every ISO week of observation."""
    year, week, _ = observed.isocalendar()
    return 1.0 + 0.025 * _clip(normal(*key, "week", year, week), -2.4, 2.4)


def _sale_factor(key: tuple[object, ...], observed: date) -> float:
    """The share of the price left while a sale of 3 to 6 days with 15 to 40% off runs, else 1."""
    if unit(*key, "sale-prone") >= _SALE_PRONE_SHARE:
        return 1.0
    day = observed.toordinal()
    # A sale starts on any day of its block and may run into the next block, so that every day
    # is equally likely to fall in a sale.
    for block in (day // _SALE_BLOCK_DAYS, day // _SALE_BLOCK_DAYS - 1):
        if unit(*key, "sale", block) >= _SALE_CHANCE:
            continue
        start = block * _SALE_BLOCK_DAYS + int(_SALE_BLOCK_DAYS * unit(*key, "sale-start", block))
        length = 3 + int(4 * unit(*key, "sale-length", block))
        if start <= day < start + length:
            return 1.0 - (0.15 + 0.25 * unit(*key, "sale-discount", block))
    return 1.0


def _clip(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))
