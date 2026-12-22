"""Geodesy helpers."""

from __future__ import annotations

import math
from collections.abc import Iterable

EARTH_RADIUS_KM = 6371.0088


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in km."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def mean_point(points: Iterable[tuple[float, float]]) -> tuple[float, float]:
    """Arithmetic mean of (lat, lon) points, independent of their order (summary.home, ARCHITECTURE.md §9).

    Raises ValueError when there is no point.
    """
    pts = list(points)
    if not pts:
        raise ValueError("mean_point needs at least one point")
    return math.fsum(lat for lat, _ in pts) / len(pts), math.fsum(lon for _, lon in pts) / len(pts)
