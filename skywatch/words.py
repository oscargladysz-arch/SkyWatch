"""Counts in texts (ARCHITECTURE.md, the rule after the vocabulary table). Standard library only."""

from __future__ import annotations


def plural(n: int, singular: str, plural: str | None = None) -> str:
    """The count, a space and the noun: `singular` when `n` is 1, else `plural` (default: `singular` + "s").

    plural(1, "trip") == "1 trip", plural(0, "trip") == "0 trips", plural(3, "entry", "entries") == "3 entries".
    """
    if n == 1:
        return f"{n} {singular}"
    return f"{n} {singular + 's' if plural is None else plural}"
