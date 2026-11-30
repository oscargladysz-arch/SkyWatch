"""Deterministic synthetic fare model shared by the demo seed and the mock API.

Pure functions, no I/O, no network, no global RNG. Every pseudo-random draw is derived from a
stable hash of its inputs, so identical inputs produce identical prices across processes and
platforms (PYTHONHASHSEED has no effect).

Price model (round-trip economy, USD):
    base = (170 + 0.072 * great_circle_km) * region multiplier * remote-island premium
           * per-origin multiplier * per-route factor (0.90-1.12)
which yields e.g. JFK-Reykjavik ~$460, JFK-Amsterdam ~$575, JFK-Tokyo ~$920, JFK-Lagos ~$1,050,
JFK-Sydney ~$1,430 and Pacific microstates well above $2,000.
"""

from __future__ import annotations

import hashlib
import math
from datetime import date, timedelta

from ..catalog import City, Nation, Origin
from ..geo import haversine_km

# DCA is perimeter-restricted (long-haul always connects); JFK has the most competition.
ORIGIN_MULTIPLIER: dict[str, float] = {
    "EWR": 1.00,
    "JFK": 0.97,
    "PHL": 1.06,
    "IAD": 1.02,
    "BWI": 1.04,
    "DCA": 1.09,
}

REGION_MULTIPLIER: dict[str, float] = {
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

# Remote Pacific microstates: thin service, very expensive per km.
PACIFIC_MICROSTATES: frozenset[str] = frozenset({"KI", "TV", "NR", "MH", "FM", "PW", "SB", "VU", "WS", "TO"})
# Other remote islands with a smaller premium.
REMOTE_ISLANDS: frozenset[str] = frozenset({"FJ", "PG", "TL", "KM", "ST", "SC", "MU", "MV", "CV", "MG"})

# Plausible marketing carriers (IATA) per region; names resolve through config/airlines.json.
CARRIERS_BY_REGION: dict[str, tuple[str, ...]] = {
    "South America": ("LA", "AV", "CM", "AR", "AA", "UA", "DL"),
    "Central America": ("CM", "AV", "UA", "AA", "DL", "B6"),
    "Caribbean": ("B6", "AA", "DL", "UA", "BW"),
    "Oceania": ("QF", "NZ", "FJ", "UA", "AA"),
    "Europe": ("DL", "UA", "AA", "FI", "SK", "KL", "LH", "LO", "TP", "AY", "TK"),
    "Middle East & Caucasus": ("TK", "EK", "QR", "EY", "LY", "RJ", "WY", "GF", "SV"),
    "Central Asia": ("TK", "HY", "KC", "LH"),
    "South Asia": ("AI", "EK", "QR", "EY", "TK", "UL"),
    "East Asia": ("NH", "JL", "KE", "OZ", "CA", "MU", "CX", "UA"),
    "Southeast Asia": ("SQ", "TG", "VN", "CX", "BR", "CI", "PR", "MH"),
    "North Africa": ("AT", "MS", "TK", "AH"),
    "West Africa": ("ET", "AT", "AF", "TK", "DL", "HF"),
    "Central Africa": ("ET", "AF", "TK", "SN", "KQ"),
    "East Africa": ("ET", "KQ", "QR", "EK", "TK"),
    "Southern Africa": ("SA", "ET", "QR", "EK", "DL", "UA"),
}
DEFAULT_CARRIERS: tuple[str, ...] = ("DL", "UA", "AA")


def unit(*parts: object) -> float:
    """Deterministic uniform draw in [0, 1) from the given parts."""
    digest = hashlib.blake2b("|".join(str(p) for p in parts).encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") / 2.0**64


def signed(*parts: object) -> float:
    """Deterministic uniform draw in [-1, 1)."""
    return 2.0 * unit(*parts) - 1.0


def normal(*parts: object) -> float:
    """Deterministic standard-normal draw (Box-Muller on two hashed uniforms)."""
    u1 = max(unit(*parts, "n1"), 1e-12)
    u2 = unit(*parts, "n2")
    return math.sqrt(-2.0 * math.log(u1)) * math.cos(2.0 * math.pi * u2)


def route_distance_km(origin: Origin, city: City) -> float:
    return haversine_km(origin.lat, origin.lon, city.lat, city.lon)


def remote_premium(iso2: str) -> float:
    if iso2 in PACIFIC_MICROSTATES:
        return 1.75
    if iso2 in REMOTE_ISLANDS:
        return 1.25
    return 1.0


def base_fare(origin: Origin, city: City, nation: Nation, *, seed: object = 0) -> float:
    """Typical round-trip economy price for one route, before daily movement."""
    km = route_distance_km(origin, city)
    raw = 170.0 + 0.072 * km
    factor = 0.90 + 0.22 * unit(seed, "route-factor", origin.iata, city.code)
    return (
        raw
        * REGION_MULTIPLIER.get(nation.region, 1.10)
        * remote_premium(nation.iso2)
        * ORIGIN_MULTIPLIER.get(origin.iata, 1.0)
        * factor
    )


def typical_stops(km: float, iso2: str, *parts: object) -> int:
    """0 stops for short hops, usually 1 for long-haul, 2 for remote islands / thin markets."""
    u = unit(*parts, "stops")
    if km < 2500:
        return 0 if u < 0.6 else 1
    if iso2 in PACIFIC_MICROSTATES or iso2 in REMOTE_ISLANDS:
        return 2 if u < 0.6 else 1
    if km < 7500:
        return 0 if u < 0.35 else 1
    return 1 if u < 0.8 else 2


def one_way_minutes(km: float, stops: int, *parts: object) -> int:
    """Door-to-door one-way duration: cruise at ~830 km/h, 45 min overhead, ~2 h per connection."""
    jitter = 0.95 + 0.1 * unit(*parts, "duration")
    return int(round((km / 830.0 * 60.0 + 45 + stops * 120) * jitter))


def pick_carrier(region: str, *parts: object) -> str:
    carriers = CARRIERS_BY_REGION.get(region, DEFAULT_CARRIERS)
    return carriers[int(unit(*parts, "carrier") * len(carriers))]


def next_weekday(start: date, weekday: int) -> date:
    """First date >= start whose weekday() == weekday (Mon=0 ... Sun=6)."""
    return start + timedelta(days=(weekday - start.weekday()) % 7)
