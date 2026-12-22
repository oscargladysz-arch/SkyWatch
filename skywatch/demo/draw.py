"""Deterministic random draws for the demo data (ARCHITECTURE.md §13).

Every draw comes from the SHA-256 digest of its inputs, so the same inputs give the same numbers in every process
and on every platform. Nothing reads a clock or a global random generator.
"""

from __future__ import annotations

import hashlib
import math


def unit(*parts: object) -> float:
    """A uniform draw in [0, 1) from the SHA-256 digest of the parts."""
    digest = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).digest()
    # 53 bits, the precision of a float, so that the quotient stays below 1.0.
    return (int.from_bytes(digest[:8], "big") >> 11) / 2.0**53


def normal(*parts: object) -> float:
    """A draw from approximately N(0, 1): Box-Muller on two uniform draws."""
    u1 = 1.0 - unit(*parts, "n1")  # in (0, 1], so the logarithm is finite
    u2 = unit(*parts, "n2")
    return math.sqrt(-2.0 * math.log(u1)) * math.cos(2.0 * math.pi * u2)
