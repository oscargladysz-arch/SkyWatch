"""Deterministic booking / dashboard links (ARCHITECTURE.md §5.6)."""

from __future__ import annotations

from urllib.parse import quote_plus

GOOGLE_FLIGHTS_BASE = "https://www.google.com/travel/flights"
AVIASALES_BASE = "https://www.aviasales.com"


def google_flights_link(origin: str, dest: str, depart_date: str, return_date: str) -> str:
    """Pre-filled round-trip Google Flights search.

    https://www.google.com/travel/flights?q=Flights+to+{DEST}+from+{ORIG}+on+{DEPART}+through+{RETURN}
    `dest` should be the arrival airport when known, else the city code.
    """
    q = f"Flights to {dest.upper()} from {origin.upper()} on {depart_date} through {return_date}"
    return f"{GOOGLE_FLIGHTS_BASE}?q={quote_plus(q)}"


def aviasales_link(path_or_url: str | None) -> str | None:
    """Absolute Aviasales URL from the API's relative `link` (e.g. '/search/JFK1401BCN18011?t=...')."""
    if not path_or_url:
        return None
    s = path_or_url.strip()
    if s.startswith("http://") or s.startswith("https://"):
        return s
    if not s.startswith("/"):
        s = "/" + s
    return AVIASALES_BASE + s


def dashboard_nation_link(base_url: str | None, iso2: str) -> str | None:
    """SkyWatch deep link: {base_url}#nation/{ISO2} (base_url like https://user.github.io/SkyWatch/)."""
    if not base_url:
        return None
    base = base_url.split("#", 1)[0]
    if not base.endswith("/"):
        base += "/"
    return f"{base}#nation/{iso2.upper()}"
