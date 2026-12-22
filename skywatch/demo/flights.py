"""Synthetic flights between a home airport and a city, for the fake source (ARCHITECTURE.md §13).

``flight`` gives the flight of one direction on one day. It draws everything from the SHA-256 digest of its inputs,
so the same inputs give the same flight in every process and on every platform. Distances, time zones and the
minimum travel time of §5.1 are real; the timetable is not: which days have a nonstop flight, the airline, the
take-off time and the wait between two flights are drawn. The places where a trip changes planes and the airlines
that fly there come from a table by region.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from typing import TYPE_CHECKING, Literal, NamedTuple
from zoneinfo import ZoneInfo

from ..geo import haversine_km
from ..trips import min_travel_minutes
from .draw import unit

if TYPE_CHECKING:
    from ..catalog import City, Origin

Direction = Literal["out", "back"]


class Place(NamedTuple):
    code: str
    lat: float
    lon: float
    tz: str


@dataclass(frozen=True, slots=True)
class Leg:
    """One flight without a stop. Both times are local to the airport and carry their zone."""

    origin: str
    dest: str
    departs: datetime
    arrives: datetime
    airline: str
    number: str

    @property
    def minutes(self) -> int:
        return round((self.arrives.astimezone(UTC) - self.departs.astimezone(UTC)).total_seconds() / 60)


Legs = tuple[Leg, ...]

_HUBS: dict[str, Place] = {
    place.code: place
    for place in (
        Place("MIA", 25.79, -80.29, "America/New_York"),
        Place("PTY", 9.07, -79.38, "America/Panama"),
        Place("BOG", 4.70, -74.15, "America/Bogota"),
        Place("LIM", -12.02, -77.11, "America/Lima"),
        Place("LAX", 33.94, -118.41, "America/Los_Angeles"),
        Place("HNL", 21.32, -157.92, "Pacific/Honolulu"),
        Place("NAN", -17.76, 177.44, "Pacific/Fiji"),
        Place("KEF", 63.99, -22.62, "Atlantic/Reykjavik"),
        Place("DUB", 53.42, -6.27, "Europe/Dublin"),
        Place("LHR", 51.47, -0.45, "Europe/London"),
        Place("LIS", 38.77, -9.13, "Europe/Lisbon"),
        Place("CDG", 49.01, 2.55, "Europe/Paris"),
        Place("FRA", 50.03, 8.57, "Europe/Berlin"),
        Place("IST", 41.26, 28.74, "Europe/Istanbul"),
        Place("CMN", 33.37, -7.59, "Africa/Casablanca"),
        Place("ADD", 8.98, 38.80, "Africa/Addis_Ababa"),
        Place("DOH", 25.27, 51.61, "Asia/Qatar"),
        Place("ICN", 37.46, 126.44, "Asia/Seoul"),
        Place("HND", 35.55, 139.78, "Asia/Tokyo"),
        Place("TPE", 25.08, 121.23, "Asia/Taipei"),
    )
}
_AIRLINES: dict[str, tuple[str, str]] = {  # the airline at each hub: name, code
    "MIA": ("American Airlines", "AA"),
    "PTY": ("Copa Airlines", "CM"),
    "BOG": ("Avianca", "AV"),
    "LIM": ("LATAM Airlines", "LA"),
    "LAX": ("Delta Air Lines", "DL"),
    "HNL": ("Hawaiian Airlines", "HA"),
    "NAN": ("Fiji Airways", "FJ"),
    "KEF": ("Icelandair", "FI"),
    "DUB": ("Aer Lingus", "EI"),
    "LHR": ("British Airways", "BA"),
    "LIS": ("TAP Air Portugal", "TP"),
    "CDG": ("Air France", "AF"),
    "FRA": ("Lufthansa", "LH"),
    "IST": ("Turkish Airlines", "TK"),
    "CMN": ("Royal Air Maroc", "AT"),
    "ADD": ("Ethiopian Airlines", "ET"),
    "DOH": ("Qatar Airways", "QR"),
    "ICN": ("Korean Air", "KE"),
    "HND": ("ANA", "NH"),
    "TPE": ("EVA Air", "BR"),
}
_NONSTOP_AIRLINES: tuple[tuple[str, str], ...] = (
    ("United Airlines", "UA"),
    ("Delta Air Lines", "DL"),
    ("American Airlines", "AA"),
    ("JetBlue", "B6"),
)
_REGION_HUBS: dict[str, tuple[str, ...]] = {  # in the order in which a trip with two stops passes them
    "South America": ("MIA", "PTY", "BOG", "LIM"),
    "Central America": ("MIA", "PTY"),
    "Caribbean": ("MIA", "PTY"),
    "Oceania": ("LAX", "HNL", "NAN"),
    "Europe": ("KEF", "DUB", "LHR", "LIS", "CDG", "FRA"),
    "Middle East & Caucasus": ("LHR", "FRA", "IST"),
    "Central Asia": ("LHR", "FRA", "IST"),
    "South Asia": ("LHR", "FRA", "IST", "DOH"),
    "East Asia": ("LAX", "HND", "ICN"),
    "Southeast Asia": ("LAX", "HND", "ICN", "TPE"),
    "North Africa": ("LIS", "CDG", "FRA"),
    "West Africa": ("LIS", "CDG", "CMN"),
    "Central Africa": ("LIS", "CDG", "ADD"),
    "East Africa": ("CDG", "DOH", "ADD"),
    "Southern Africa": ("LHR", "DOH", "ADD"),
}

_NONSTOP_AIRPORTS = {"JFK": 0.9, "EWR": 0.8, "IAD": 0.6, "PHL": 0.4, "BWI": 0.3}  # chance of a nonstop route
_NO_NONSTOP_SHARE = 0.15  # cities without a nonstop flight from any home airport
_NONSTOP_DAYS = 0.75  # share of the days on which a nonstop route is flown
_NONSTOP_MAX_KM = 15_000.0
_TWO_STOPS_MIN_KM = 11_000.0
_TWO_STOPS_SHARE = 0.35


@lru_cache(maxsize=200_000)
def flight(city: City, region: str, home: Origin, direction: Direction, day: date, seed: int, *, easy: bool) -> Legs:
    """The flight between the home airport and the city that takes off on ``day``.

    With ``easy`` every flight is nonstop, takes the minimum travel time and leaves in the morning.
    """
    key = (seed, "flight", city.code, home.iata, direction, day)
    at_home = Place(home.iata, home.lat, home.lon, home.tz)
    airport = city.airports[int(len(city.airports) * unit(seed, "airport", city.code, home.iata))]
    abroad = Place(airport, city.lat, city.lon, city.tz or "UTC")
    hubs = () if easy else _hubs(city, region, home, key)
    places = [at_home, *hubs, abroad]
    if direction == "back":
        places.reverse()

    first, last = (8 * 12, 12 * 12) if easy else (7 * 12, 22 * 12)  # take-off, in steps of 5 minutes
    step = first + int((last - first) * unit(*key, "take-off"))
    departs = datetime.combine(day, time(step // 12, step % 12 * 5), ZoneInfo(places[0].tz))
    legs: list[Leg] = []
    for index, (a, b) in enumerate(zip(places, places[1:])):
        minutes = min_travel_minutes(haversine_km(a.lat, a.lon, b.lat, b.lon))
        if not easy:
            minutes += 10 + int(30 * unit(*key, "slack", index))
        arrives = (departs.astimezone(UTC) + timedelta(minutes=minutes)).astimezone(ZoneInfo(b.tz))
        name, code = _airline(a, b, key)
        legs.append(Leg(a.code, b.code, departs, arrives, name, f"{code}{100 + int(900 * unit(*key, 'number', index))}"))
        wait = timedelta(minutes=5 * math.ceil(11 + 30 * unit(*key, "wait", index)))
        departs = (arrives.astimezone(UTC) + wait).astimezone(arrives.tzinfo)
    return tuple(legs)


def _hubs(city: City, region: str, home: Origin, key: tuple[object, ...]) -> tuple[Place, ...]:
    """Where the trip changes planes, seen from home; () for a nonstop flight."""
    seed = key[0]
    km = haversine_km(home.lat, home.lon, city.lat, city.lon)
    has_route = (
        km <= _NONSTOP_MAX_KM
        and unit(seed, "no-nonstop", city.code) >= _NO_NONSTOP_SHARE
        and unit(seed, "nonstop-route", city.code, home.iata) < _NONSTOP_AIRPORTS.get(home.iata, 0.0)
    )
    if has_route and unit(*key, "nonstop") < _NONSTOP_DAYS:
        return ()
    names = [name for name in _REGION_HUBS[region] if name not in city.airports]
    first = int(len(names) * unit(*key, "hub"))
    if km >= _TWO_STOPS_MIN_KM and unit(*key, "two stops") < _TWO_STOPS_SHARE and first + 1 < len(names):
        return (_HUBS[names[first]], _HUBS[names[first + 1]])
    return (_HUBS[names[first]],)


def _airline(a: Place, b: Place, key: tuple[object, ...]) -> tuple[str, str]:
    """The airline of the hub at one end of the leg, the farther one first; any big one for a nonstop flight."""
    for place in (b, a):
        if place.code in _AIRLINES and place.code in _HUBS:
            return _AIRLINES[place.code]
    return _NONSTOP_AIRLINES[int(len(_NONSTOP_AIRLINES) * unit(*key, "airline"))]
