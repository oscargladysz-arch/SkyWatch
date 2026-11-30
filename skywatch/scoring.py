"""Historical scoring math (ARCHITECTURE.md §7.1, §7.4, §7.5). Pure functions, no I/O.

Every route is scored with exactly the same formulas against its *own* history; there are no
regional weights anywhere in this module.

Rounding: every 1-decimal value is rounded **half-up** (away from zero on exact ties) with exact
decimal arithmetic, so ``4.95 -> 5.0`` and ``56.25 -> 56.3`` regardless of binary float noise.
``drop_pct`` is rounded *before* it is classified into a tier (§7.4).
"""

from __future__ import annotations

import bisect
import statistics
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from .colors import score_color
from .models import DealTier, TripWindow

DEFAULT_CLAMP_PCT: float = 40.0

#: Tier thresholds on the rounded ``drop_pct`` (applied in order, §7.4).
STEAL_MIN = 30.0
GREAT_DEAL_MIN = 15.0
GOOD_DEAL_MIN = 5.0
TYPICAL_ABOVE = -5.0  # strictly greater than
ABOVE_AVG_ABOVE = -20.0  # strictly greater than

DEAL_TIERS: tuple[DealTier, ...] = ("STEAL", "GREAT_DEAL", "GOOD_DEAL")
ALL_TIERS: tuple[DealTier, ...] = ("STEAL", "GREAT_DEAL", "GOOD_DEAL", "TYPICAL", "ABOVE_AVG", "OVERPRICED")

#: Upper edges (km) of the provisional distance bands: [0,2500) [2500,5000) ... [12500, inf).
DISTANCE_BAND_EDGES_KM: tuple[float, ...] = (2500.0, 5000.0, 7500.0, 10000.0, 12500.0)
#: Below this many peers in a (band, window) group, rank against the whole window instead.
MIN_BAND_PEERS = 5
PPK_WEIGHT = 0.6
SPREAD_WEIGHT = 0.4

_ONE_DP = Decimal("0.1")


# --------------------------------------------------------------------------- rounding helpers
def _dec(value: float | int | Decimal) -> Decimal:
    """Exact Decimal for an int, or the shortest round-tripping decimal of a float."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise TypeError("bool is not a number here")
    if isinstance(value, int):
        return Decimal(value)
    return Decimal(repr(float(value)))


def round_half_up(value: float | int | Decimal, ndigits: int = 1) -> float:
    """Round half away from zero to ``ndigits`` decimals and return a float (e.g. 4.95 -> 5.0)."""
    quantum = Decimal(1).scaleb(-ndigits)
    return float(_dec(value).quantize(quantum, rounding=ROUND_HALF_UP))


def _clamp(value: Decimal, lo: Decimal, hi: Decimal) -> Decimal:
    return max(lo, min(hi, value))


# --------------------------------------------------------------------------- §7.4 formulas
def compute_drop_pct(median: float, price: float) -> float:
    """``round((M - P) / M * 100, 1)``; positive means cheaper than the route's normal price.

    Computed with exact decimal arithmetic so ties such as 4.95 always round up to 5.0.
    """
    m = _dec(median)
    if m <= 0:
        raise ValueError(f"median must be positive, got {median!r}")
    drop = (m - _dec(price)) / m * 100
    return float(drop.quantize(_ONE_DP, rounding=ROUND_HALF_UP))


def deal_score(drop_pct: float, clamp_pct: float = DEFAULT_CLAMP_PCT) -> float:
    """``round(clamp(50 + drop_pct * 50 / clamp_pct, 0, 100), 1)``: 50 = median, 100 = +clamp%, 0 = -clamp%."""
    clamp = _dec(clamp_pct)
    if clamp <= 0:
        raise ValueError(f"clamp_pct must be positive, got {clamp_pct!r}")
    raw = Decimal(50) + _dec(drop_pct) * 50 / clamp
    return float(_clamp(raw, Decimal(0), Decimal(100)).quantize(_ONE_DP, rounding=ROUND_HALF_UP))


def classify_tier(drop_pct: float) -> DealTier:
    """Tier for a drop percentage; thresholds applied in order (§7.4).

    The value is rounded half-up to 1 decimal first (idempotent for ``compute_drop_pct`` output),
    so rounding always happens before classification: 4.95 -> 5.0 -> GOOD_DEAL.
    """
    d = round_half_up(drop_pct, 1)
    if d >= STEAL_MIN:
        return "STEAL"
    if d >= GREAT_DEAL_MIN:
        return "GREAT_DEAL"
    if d >= GOOD_DEAL_MIN:
        return "GOOD_DEAL"
    if d > TYPICAL_ABOVE:
        return "TYPICAL"
    if d > ABOVE_AVG_ABOVE:
        return "ABOVE_AVG"
    return "OVERPRICED"


def is_deal_tier(tier: str | None) -> bool:
    """True for STEAL / GREAT_DEAL / GOOD_DEAL (the tiers counted as `deals_count`)."""
    return tier in DEAL_TIERS


# --------------------------------------------------------------------------- §7.1 baseline stats
def baseline_stats(values: Sequence[int]) -> dict[str, Any] | None:
    """BaselineStats over daily-lowest prices, or None when there are no values.

    ``median`` = ``statistics.median``; ``p25`` = ``statistics.quantiles(v, n=4, method="inclusive")[0]``
    (the value itself when there is a single day). Both are rounded half-up to 1 decimal; with
    integer prices they are exact multiples of 0.25 so the rounding is fully deterministic.
    """
    vals = sorted(int(v) for v in values)
    if not vals:
        return None
    median = statistics.median(vals)
    p25 = vals[0] if len(vals) == 1 else statistics.quantiles(vals, n=4, method="inclusive")[0]
    return {
        "median": round_half_up(median, 1),
        "p25": round_half_up(p25, 1),
        "min": vals[0],
        "max": vals[-1],
        "sample_days": len(vals),
    }


# --------------------------------------------------------------------------- §7.5 provisional score
def distance_band(km: float) -> int:
    """Index of the distance band (0..5) for a great-circle distance in km."""
    return bisect.bisect_right(DISTANCE_BAND_EDGES_KM, float(km))


def percentile_scores(values: Sequence[float]) -> list[float]:
    """``100 * (1 - rank)`` for each value against the whole group (lower value => higher score).

    ``rank = (count(v < x) + 0.5 * (count(v == x) - 1)) / (n - 1)``; a group of one scores 50.
    """
    n = len(values)
    if n == 0:
        return []
    if n == 1:
        return [50.0]
    ordered = sorted(values)
    out: list[float] = []
    for x in values:
        lo = bisect.bisect_left(ordered, x)
        hi = bisect.bisect_right(ordered, x)
        rank = (lo + 0.5 * (hi - lo - 1)) / (n - 1)
        out.append(100.0 * (1.0 - rank))
    return out


def spread_score(price: float, city_prices: Sequence[float], clamp_pct: float = DEFAULT_CLAMP_PCT) -> float:
    """Price vs the median of the same city's current prices across origins (same window).

    With >= 2 prices: ``clamp(50 + spread_pct * 50 / clamp_pct, 0, 100)`` where
    ``spread_pct = (city_median - P) / city_median * 100``. Otherwise 50.
    """
    if len(city_prices) < 2:
        return 50.0
    med = float(statistics.median(city_prices))
    if med <= 0:
        return 50.0
    spread_pct = (med - float(price)) / med * 100.0
    return max(0.0, min(100.0, 50.0 + spread_pct * 50.0 / float(clamp_pct)))


@dataclass(frozen=True, slots=True)
class ProvisionalInput:
    """One route with a current (primary) fare, as needed by the provisional value score."""

    key: str
    city: str
    window: TripWindow
    price_usd: int
    distance_km: float

    @property
    def ppk(self) -> float:
        """USD per great-circle km (distance floored at 1 km to stay finite)."""
        return self.price_usd / max(self.distance_km, 1.0)


def provisional_value_scores(
    items: Iterable[ProvisionalInput], clamp_pct: float = DEFAULT_CLAMP_PCT
) -> dict[str, tuple[float, str]]:
    """Day-1 "Warmup Preview" score per route key -> ``(provisional_value_score, provisional_color)``.

    ``0.6 * ppk_score + 0.4 * spread_score`` (§7.5). Peers for the price-per-km percentile are the
    routes with a current fare in the same distance band **and** window; when that group has fewer
    than 5 members the whole window is used instead.
    """
    rows = list(items)
    by_window: dict[str, list[ProvisionalInput]] = defaultdict(list)
    by_band: dict[tuple[str, int], list[ProvisionalInput]] = defaultdict(list)
    by_city: dict[tuple[str, str], list[float]] = defaultdict(list)
    for it in rows:
        by_window[it.window].append(it)
        by_band[(it.window, distance_band(it.distance_km))].append(it)
        by_city[(it.city, it.window)].append(float(it.price_usd))

    ppk_score: dict[str, float] = {}
    window_scores: dict[str, dict[str, float]] = {}
    for window, group in by_window.items():
        window_scores[window] = dict(zip((g.key for g in group), percentile_scores([g.ppk for g in group])))
    for (window, _band), group in by_band.items():
        if len(group) >= MIN_BAND_PEERS:
            ppk_score.update(zip((g.key for g in group), percentile_scores([g.ppk for g in group])))
        else:
            for g in group:
                ppk_score[g.key] = window_scores[window][g.key]

    out: dict[str, tuple[float, str]] = {}
    for it in rows:
        spread = spread_score(it.price_usd, by_city[(it.city, it.window)], clamp_pct)
        score = round_half_up(PPK_WEIGHT * ppk_score[it.key] + SPREAD_WEIGHT * spread, 1)
        out[it.key] = (score, score_color(score))
    return out
