"""Travelpayouts Aviasales Data API v3 calls (ARCHITECTURE.md §5.1, §5.2).

Verified against the official docs (support.travelpayouts.com, "Aviasales Data API", updated
2026-11-19) and the rate-limit table ("API rate limits", 2026-10-22):

* Auth: ``X-Access-Token`` header (or ``token`` param). Responses: ``{"success", "data", "error"}``
  plus ``currency`` for ``prices_for_dates``.
* ``/aviasales/v3/prices_for_dates``: ``origin``/``destination`` take a city OR an airport IATA
  code (destination optional when origin is set); ``one_way`` defaults to true; ``market``
  defaults to ``ru`` (so we always send ``market=us``); ``limit`` max 1000; cached prices found in
  the last 48 h. Rows carry ``origin_airport``/``destination_airport``. Limit: 600 requests/min.
* ``/aviasales/v3/get_latest_prices``: ``origin`` takes a city or airport code; rows are city-level
  (``origin``/``destination``, no airport fields), so metro rows are attributed only to the queried
  airport (§5.3). Limit: 300 requests/min.
* HTTP 429 when a per-minute limit is exceeded; ``X-Rate-Limit-*`` headers report the budget.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ..config import Settings
from .http import FetchResult, ProviderClient

PROVIDER = "travelpayouts"
ENDPOINT_DATES = "prices_for_dates"
ENDPOINT_LATEST = "get_latest_prices"
PATHS: dict[str, str] = {
    ENDPOINT_DATES: "/aviasales/v3/prices_for_dates",
    ENDPOINT_LATEST: "/aviasales/v3/get_latest_prices",
}


def _flag(value: bool) -> str:
    return "true" if value else "false"


def make_validator(currency: str):
    """Payload check: ``success`` must not be false, ``data`` must be a list, currency must match."""
    expected = currency.lower()

    def validate(payload: Any) -> str | None:
        if not isinstance(payload, Mapping):
            return "unexpected payload (not an object)"
        if payload.get("success") is False:
            return f"provider error: {str(payload.get('error') or 'success=false')[:120]}"
        if not isinstance(payload.get("data"), list):
            return "unexpected payload (data is not a list)"
        cur = payload.get("currency")
        if cur and str(cur).lower() != expected:
            return f"unexpected currency {str(cur)[:8]}"
        return None

    return validate


@dataclass(slots=True)
class BulkPages:
    """All pages of one Stage-1 sweep (origin x endpoint)."""

    endpoint: str
    origin: str
    rows: list[dict[str, Any]] = field(default_factory=list)
    requests: int = 0
    errors: int = 0


class TravelpayoutsAPI:
    def __init__(self, http: ProviderClient, settings: Settings) -> None:
        self.http = http
        self.settings = settings
        self._base = settings.travelpayouts.base_url.rstrip("/")
        self._validate = make_validator(settings.search.currency)

    # ---- parameters (§5.1) -------------------------------------------------------------------
    def bulk_params(self, endpoint: str, origin: str, page: int) -> dict[str, str]:
        s = self.settings.search
        limit = str(self.settings.travelpayouts.bulk.limit)
        if endpoint == ENDPOINT_DATES:
            return {
                "origin": origin,
                "one_way": _flag(s.one_way),
                "direct": _flag(s.direct),
                "currency": s.currency,
                "market": s.market,
                "sorting": "price",
                "limit": limit,
                "page": str(page),
            }
        if endpoint == ENDPOINT_LATEST:
            return {
                "origin": origin,
                "period_type": "year",
                "one_way": _flag(s.one_way),
                "currency": s.currency,
                "limit": limit,
                "sorting": "price",
                "show_to_affiliates": "false",
                "trip_class": str(s.trip_class),
                "page": str(page),
            }
        raise ValueError(f"unknown Travelpayouts bulk endpoint {endpoint!r}")

    def gapfill_params(self, origin: str, city: str) -> dict[str, str]:
        s = self.settings.search
        return {
            "origin": origin,
            "destination": city,
            "one_way": _flag(s.one_way),
            "direct": _flag(s.direct),
            "currency": s.currency,
            "sorting": "price",
            "limit": str(self.settings.travelpayouts.gapfill.limit),
            "market": s.market,
        }

    # ---- calls -------------------------------------------------------------------------------
    async def get(self, endpoint: str, origin: str, params: dict[str, str]) -> FetchResult:
        return await self.http.get_json(
            self._base + PATHS[endpoint], params, endpoint=endpoint, origin=origin, validate=self._validate
        )

    async def bulk(self, endpoint: str, origin: str) -> BulkPages:
        """Stage 1 sweep for one origin; stops early when a page returns fewer than ``limit`` rows."""
        out = BulkPages(endpoint=endpoint, origin=origin)
        bulk = self.settings.travelpayouts.bulk
        for page in range(1, max(1, int(bulk.max_pages)) + 1):
            res = await self.get(endpoint, origin, self.bulk_params(endpoint, origin, page))
            if res.skipped:
                break
            out.requests += 1
            if not res.ok:
                out.errors += 1
                break
            rows = [r for r in res.payload["data"] if isinstance(r, dict)]
            out.rows.extend(rows)
            if len(res.payload["data"]) < int(bulk.limit):
                break
        return out

    async def route(self, origin: str, city: str) -> FetchResult:
        """Stage 2 targeted query for one monitored route."""
        return await self.get(ENDPOINT_DATES, origin, self.gapfill_params(origin, city))
