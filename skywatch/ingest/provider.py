"""What the source of fares did in one run (ARCHITECTURE.md §5.6).

There is one source, Kiwi.com (skywatch/ingest/kiwi.py). Another one would fill in the same ProviderState.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..models import ProviderStatus, StopReason

_BLOCKING_STOPS = frozenset({"http_block", "redirect", "bot_check"})


@dataclass(slots=True)
class ProviderState:
    """Filled in while the source is asked, so it is also right when the run ends early."""

    stop_reason: StopReason | None = None
    requests: int = 0  # requests sent, the two that open a session included
    searches: int = 0
    answered: int = 0  # searches that got an answer
    checked: set[str] = field(default_factory=set)  # keys of the trips with all their answers
    priced: set[str] = field(default_factory=set)  # checked trips with at least one offer that fits
    skipped: int = 0  # itineraries in a format SkyWatch cannot read
    hidden_city: int = 0  # itineraries left out as hidden-city tickets
    loop_seconds: float = 0.0  # from the first request to the end of the last answer
    notes: list[str] = field(default_factory=list)
    last_error: str | None = None  # why the run ended early, or why no search was answered
    crashed: bool = False  # an exception ended the loop and run_ingestion contained it


def provider_status(stop_reason: StopReason | None, *, answered: int) -> ProviderStatus:
    """The status of the source after a run: the first rule that applies (§5.6)."""
    if stop_reason == "disabled":
        return "disabled"
    if stop_reason in _BLOCKING_STOPS:
        return "blocked"
    if answered > 0 or stop_reason == "all_checked":
        return "ok"
    return "error"
