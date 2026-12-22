"""The helper for counts in texts (ARCHITECTURE.md, the rule after the vocabulary table).

The notes, reasons and alert texts that use it are tested with their own modules.
"""

from __future__ import annotations

import pytest

from skywatch.words import plural


@pytest.mark.parametrize(
    ("n", "expected"),
    [(0, "0 trips"), (1, "1 trip"), (2, "2 trips"), (11, "11 trips"), (21, "21 trips"), (363, "363 trips")],
)
def test_only_a_count_of_one_takes_the_singular(n: int, expected: str) -> None:
    assert plural(n, "trip") == expected


def test_a_given_plural_replaces_the_default() -> None:
    assert plural(1, "search", "searches") == "1 search"
    assert plural(0, "search", "searches") == "0 searches"
    assert plural(3, "city", plural="cities") == "3 cities"
    assert plural(2, "trip", "trips") == plural(2, "trip")


def test_the_noun_can_have_several_words() -> None:
    assert plural(1, "failed request") == "1 failed request"
    assert plural(3, "failed request") == "3 failed requests"
    assert plural(0, "state file") == "0 state files"
