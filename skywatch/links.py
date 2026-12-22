"""Deterministic links to Google Flights and to the dashboard (ARCHITECTURE.md §7.2)."""

from __future__ import annotations

import base64
import re
from collections.abc import Sequence
from datetime import date

GOOGLE_FLIGHTS_BASE = "https://www.google.com/travel/flights"

_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _varint(n: int) -> bytes:
    out = bytearray()
    while n > 0x7F:
        out.append(n & 0x7F | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


def _vi(field: int, value: int) -> bytes:
    return _varint(field << 3) + _varint(value)


def _ld(field: int, payload: bytes) -> bytes:
    return _varint(field << 3 | 2) + _varint(len(payload)) + payload


def _airport(code: str) -> bytes:
    return _vi(1, 1) + _ld(2, code.encode("utf-8"))


def _segment(day: str, frm: Sequence[str], to: Sequence[str]) -> bytes:
    body = _ld(2, day.encode("ascii"))
    body += b"".join(_ld(13, _airport(code)) for code in frm)
    body += b"".join(_ld(14, _airport(code)) for code in to)
    return _ld(3, body)


def _day(value: str) -> str:
    """`value` when it is a calendar date written as YYYY-MM-DD; raises ValueError otherwise."""
    if _DAY.fullmatch(value) is None:
        raise ValueError(f"not a YYYY-MM-DD date: {value!r}")
    return date.fromisoformat(value).isoformat()


def tfs_param(origins: Sequence[str], airports: Sequence[str], depart_date: str, return_date: str) -> str:
    """The `tfs` parameter of a Google Flights link: a round trip in economy for one adult, from every origin to
    every airport and back, as a protobuf message in base64url without padding.

    Raises ValueError for an empty list or a date that is not YYYY-MM-DD.
    """
    if not origins or not airports:
        raise ValueError("a Google Flights link needs at least one origin and one airport")
    depart, ret = _day(depart_date), _day(return_date)
    message = b"".join(
        (
            _vi(1, 28),
            _vi(2, 2),
            _segment(depart, origins, airports),
            _segment(ret, airports, origins),
            _vi(8, 1),
            _vi(9, 1),
            _vi(14, 1),
            _vi(19, 1),
        )
    )
    return base64.urlsafe_b64encode(message).rstrip(b"=").decode("ascii")


def google_flights_link(
    origins: Sequence[str],
    airports: Sequence[str],
    depart_date: str,
    return_date: str,
    *,
    market: str = "us",
    currency: str = "usd",
) -> str:
    """Google Flights deep link for these take-off days, from all home airports to all airports of the city and back.

    https://www.google.com/travel/flights?tfs={tfs_param}&hl=en&gl={market}&curr={CURRENCY}
    Raises ValueError like `tfs_param`.
    """
    param = tfs_param(origins, airports, depart_date, return_date)
    return f"{GOOGLE_FLIGHTS_BASE}?tfs={param}&hl=en&gl={market}&curr={currency.upper()}"


def dashboard_nation_link(base_url: str | None, iso2: str) -> str | None:
    """SkyWatch deep link: {base_url}#nation/{ISO2} (base_url like https://user.github.io/SkyWatch/)."""
    if not base_url:
        return None
    base = base_url.split("#", 1)[0]
    if not base.endswith("/"):
        base += "/"
    return f"{base}#nation/{iso2.upper()}"
