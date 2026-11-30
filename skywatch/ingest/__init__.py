"""Fare ingestion (Agent 1): Travelpayouts Data API v3 + optional SerpApi Google Travel Explore.

Modules: ``http`` (pacing, retries, telemetry), ``travelpayouts`` / ``serpapi`` (endpoint calls),
``normalize`` (rows -> ``Fare``), ``filters`` (long-weekend rules), ``scan_state`` (gap-fill
rotation) and ``pipeline`` (``run_ingestion``). See ARCHITECTURE.md §5.
"""

from .filters import classify_trip
from .pipeline import run_ingestion

__all__ = ["classify_trip", "run_ingestion"]
