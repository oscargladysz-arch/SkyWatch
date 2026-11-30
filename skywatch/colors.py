"""Deal colors: discrete tier colors + continuous green->yellow->red gradient (ARCHITECTURE.md §7.4).

The TypeScript twin lives in web/src/lib/colors.ts and MUST produce identical hex output.
Interpolation is linear in sRGB between stops; each channel = floor(a + (b - a) * t + 0.5).
"""

from __future__ import annotations

import math

TIER_COLORS: dict[str, str] = {
    "STEAL": "#00E676",
    "GREAT_DEAL": "#4ADE80",
    "GOOD_DEAL": "#A3E635",
    "TYPICAL": "#FBBF24",
    "ABOVE_AVG": "#FB923C",
    "OVERPRICED": "#EF4444",
}

# Muted colors for non-scored states.
WARMING_COLOR = "#22D3EE"  # muted cyan for WARMING_UP routes in strict mode (UI may lower opacity)
NO_DATA_COLOR = "#475569"  # slate

# (deal_score, hex). Stops sit at tier midpoints so tier centres match tier colors exactly.
GRADIENT_STOPS: tuple[tuple[float, str], ...] = (
    (0.0, "#EF4444"),
    (12.5, "#EF4444"),  # drop -30%  OVERPRICED centre
    (34.375, "#FB923C"),  # drop -12.5% ABOVE_AVG centre
    (50.0, "#FBBF24"),  # drop 0%    TYPICAL centre (at median)
    (62.5, "#A3E635"),  # drop +10%  GOOD_DEAL centre
    (78.125, "#4ADE80"),  # drop +22.5% GREAT_DEAL centre
    (93.75, "#00E676"),  # drop +35%  STEAL
    (100.0, "#00E676"),
)


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _round_half_up(x: float) -> int:
    return int(math.floor(x + 0.5))


def score_color(deal_score: float) -> str:
    """Continuous gradient color for a 0..100 score (values outside are clamped). Uppercase '#RRGGBB'."""
    s = min(100.0, max(0.0, float(deal_score)))
    for (s0, c0), (s1, c1) in zip(GRADIENT_STOPS, GRADIENT_STOPS[1:]):
        if s <= s1:
            t = 0.0 if s1 == s0 else (s - s0) / (s1 - s0)
            r0, g0, b0 = _rgb(c0)
            r1, g1, b1 = _rgb(c1)
            r = _round_half_up(r0 + (r1 - r0) * t)
            g = _round_half_up(g0 + (g1 - g0) * t)
            b = _round_half_up(b0 + (b1 - b0) * t)
            return f"#{r:02X}{g:02X}{b:02X}"
    return GRADIENT_STOPS[-1][1]
