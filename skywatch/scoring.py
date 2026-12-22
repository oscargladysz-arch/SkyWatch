"""Historical scoring math (ARCHITECTURE.md §7.1, §7.4, §7.5). Pure functions, no I/O.

Every trip is scored with exactly the same formulas against its *own* history; there are no
regional weights anywhere in this module.

Rounding: every 1-decimal value is rounded **half-up** (away from zero on exact ties) with exact
decimal arithmetic, so ``4.95 -> 5.0`` and ``56.25 -> 56.3`` regardless of binary float noise.
``drop_pct`` is rounded *before* it is classified into a tier (§7.4).
"""

from __future__ import annotations

import bisect
import math
import statistics
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any

from .colors import score_color
from .models import DealTier, TripType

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
#: Below this many peers in a (trip type, band) group, rank against the whole trip type instead.
MIN_BAND_PEERS = 5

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
    """``round((M - P) / M * 100, 1)``; positive means cheaper than the trip's normal price.

    Computed with exact decimal arithmetic so ties such as 4.95 always round up to 5.0.
    """
    m = _dec(median)
    if m <= 0:
        raise ValueError(f"median must be positive, got {median!r}")
    drop = (m - _dec(price)) / m * 100
    return float(drop.quantize(_ONE_DP, rounding=ROUND_HALF_UP)) + 0.0  # 0.0 for a drop that rounds to -0.0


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


def percentile_scores(values: Sequence[float]) -> list[Fraction]:
    """``100 * (1 - rank)`` for each value against the whole group (lower value => higher score), as exact fractions.

    ``rank = (count(v < x) + 0.5 * (count(v == x) - 1)) / (n - 1)``; a group of one scores 50.
    """
    n = len(values)
    if n == 1:
        return [Fraction(50)]
    ordered = sorted(values)
    out: list[Fraction] = []
    for x in values:
        lo = bisect.bisect_left(ordered, x)
        hi = bisect.bisect_right(ordered, x)
        rank = (lo + Fraction(hi - lo - 1, 2)) / (n - 1)
        out.append(100 * (1 - rank))
    return out


@dataclass(frozen=True, slots=True)
class ProvisionalInput:
    """One trip with a current fare, as needed by the provisional value score."""

    key: str  # trip key
    trip_type: TripType  # peer group: both slots of a break type rank together
    price_usd: int
    distance_km: float

    @property
    def ppk(self) -> float:
        """USD per great-circle km (distance floored at 1 km to stay finite)."""
        return self.price_usd / max(self.distance_km, 1.0)


def provisional_value_scores(items: Iterable[ProvisionalInput]) -> dict[str, tuple[float, str]]:
    """The preview score per trip key -> ``(provisional_value_score, provisional_color)`` (§7.5).

    The percentile of the price per km among the peers, computed exactly and rounded half-up once. Peers are the
    trips with a current fare of the same trip type **and** distance band; when that group has fewer than 5
    members, the trip ranks against every trip with a fare of its trip type. A trip without a peer scores 50.
    """
    rows = list(items)
    by_type: dict[TripType, list[ProvisionalInput]] = defaultdict(list)
    by_band: dict[tuple[TripType, int], list[ProvisionalInput]] = defaultdict(list)
    for it in rows:
        by_type[it.trip_type].append(it)
        by_band[(it.trip_type, distance_band(it.distance_km))].append(it)

    type_scores: dict[str, Fraction] = {}
    for group in by_type.values():
        type_scores.update(zip((g.key for g in group), percentile_scores([g.ppk for g in group])))
    exact: dict[str, Fraction] = {}
    for group in by_band.values():
        if len(group) >= MIN_BAND_PEERS:
            exact.update(zip((g.key for g in group), percentile_scores([g.ppk for g in group])))
        else:
            exact.update((g.key, type_scores[g.key]) for g in group)

    out: dict[str, tuple[float, str]] = {}
    for it in rows:
        score = math.floor(exact[it.key] * 10 + Fraction(1, 2)) / 10
        out[it.key] = (score, score_color(score))
    return out
