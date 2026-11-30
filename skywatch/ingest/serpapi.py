"""Optional SerpApi Google Travel Explore enrichment (ARCHITECTURE.md §5.7).

Verified against serpapi.com/google-travel-explore-api: ``departure_id`` takes an uppercase airport
IATA code (or a location kgmid); ``type=1`` round trip (default); ``travel_duration=2`` one week
(default; ``1`` = weekend trips, too short for the 3-7 night windows: the first live run kept none of
them); ``month=0`` all months in the next 6; ``currency`` defaults to USD. Results are in ``destinations[]``
(``destination_airport.code``, ``start_date``, ``end_date``, ``flight_price``, ``airline_code``,
``number_of_stops``, ``flight_duration``; extra fields such as ``hotel_price``/``link`` are ignored).
SerpApi answers HTTP 200 with ``{"error": "Google hasn't returned any results ..."}`` for an empty
search; that is a successful, empty result. Cached repeats are free, but every call is counted
against our own hard guard anyway (conservative).

The quota guard itself lives in ``TelemetryRecorder`` (counters persist in ``data/telemetry.json``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from ..config import Settings
from .http import FetchResult, ProviderClient

PROVIDER = "serpapi"
ENDPOINT = "google_travel_explore"
MAX_RETRIES = 1  # each attempt may cost a search; keep retries minimal
_EMPTY_RESULT_MARKERS = ("hasn't returned any results", "has not returned any results", "no results")


def validate(payload: Any) -> str | None:
    if not isinstance(payload, Mapping):
        return "unexpected payload (not an object)"
    error = payload.get("error")
    if error and not any(m in str(error).lower() for m in _EMPTY_RESULT_MARKERS):
        return f"provider error: {str(error)[:120]}"
    destinations = payload.get("destinations")
    if destinations is not None and not isinstance(destinations, list):
        return "unexpected payload (destinations is not a list)"
    return None


def trip_nights(row: Mapping[str, Any]) -> int | None:
    """Nights between ``start_date`` and ``end_date`` (YYYY-MM-DD), or None when either is unusable."""
    try:
        return (date.fromisoformat(str(row.get("end_date"))[:10]) - date.fromisoformat(str(row.get("start_date"))[:10])).days
    except ValueError:
        return None


def diagnostics_note(
    origins: Sequence[str],
    received: int,
    kept: int,
    dropped: Mapping[str, int],
    countries: Mapping[str, int],
    nights: Mapping[int, int],
) -> str:
    """One-line telemetry note: what the Explore searches returned and why rows were dropped.

    ``countries`` counts the destinations dropped as unmonitored (outside the 167 nations), so a
    run shows whether Google answered with places we never track (e.g. US cities)."""
    ranked = lambda counts: sorted(counts.items(), key=lambda kv: (-kv[1], str(kv[0])))  # noqa: E731
    parts = [f"SerpApi {'+'.join(origins) or '-'}: {received} destinations, {kept} kept"]
    if dropped:
        reasons = []
        for reason, n in ranked(dropped):
            text = f"{reason} {n}"
            if reason == "unmonitored" and countries:
                text += " (" + ", ".join(f"{c} {k}" for c, k in ranked(countries)[:5]) + ")"
            reasons.append(text)
        parts.append("dropped: " + "; ".join(reasons))
    if nights:
        parts.append("trip nights: " + ", ".join(f"{n}n x{k}" for n, k in sorted(nights.items())))
    return ". ".join(parts)


def destinations(payload: Any) -> list[dict[str, Any]]:
    rows = payload.get("destinations") if isinstance(payload, Mapping) else None
    return [r for r in rows or [] if isinstance(r, dict)]


def rotation(origins: Sequence[str], start_index: int, count: int) -> list[str]:
    """``count`` origins in canonical order, starting at ``start_index`` and wrapping around."""
    n = len(origins)
    if n == 0 or count <= 0:
        return []
    return [origins[(start_index + i) % n] for i in range(min(count, n))]


class SerpApiExplore:
    def __init__(self, http: ProviderClient, settings: Settings, api_key: str) -> None:
        self.http = http
        self.settings = settings
        self._api_key = api_key

    def params(self, origin: str) -> dict[str, str]:
        base = {
            "engine": ENDPOINT,
            "type": 1,
            "travel_duration": 2,
            "month": 0,
            "currency": "USD",
            "gl": "us",
            "hl": "en",
        }
        base.update(dict(self.settings.serpapi.params or {}))
        out = {k: str(v) for k, v in base.items() if v is not None}
        out["departure_id"] = origin
        out["api_key"] = self._api_key
        return out

    async def explore(self, origin: str) -> FetchResult:
        return await self.http.get_json(
            self.settings.serpapi.base_url, self.params(origin), endpoint=ENDPOINT, origin=origin, validate=validate
        )
