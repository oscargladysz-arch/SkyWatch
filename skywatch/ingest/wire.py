"""The messages of Kiwi.com's public MCP server (ARCHITECTURE.md §5.3). Pure: no I/O.

The server speaks JSON-RPC 2.0 in POST requests ("streamable HTTP" of the Model Context Protocol). A run opens a
session with two messages, `initialize` and the notification `notifications/initialized`, and then sends one
message per search: a call of the tool `search-flight`. An answer is a JSON object, alone or as an event of an
event stream.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any

from ..models import Bags, Flight, Offer, is_booking_link
from .http import scrub

if TYPE_CHECKING:
    from .plan import SearchWindow

PROTOCOL_VERSION = "2025-06-18"
SEARCH_TOOL = "search-flight"
MAX_RESULTS = 15  # the most itineraries one answer holds
ERROR_CHARS = 200
NAME_CHARS = 60  # of an airline name

_WEB_ADDRESS = re.compile(r"[:@]|\.\w\w|\w\w/|/\w\w")  # the slash of "S/A" is none
_LINE_END = re.compile(r"\r\n|\r|\n")
_LOCAL_TIME = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2})(:[0-9]{2}(\.[0-9]+)?)?")


class WireError(ValueError):
    """The answer holds no result. The text says why, in at most ERROR_CHARS characters and without a URL."""

    def __init__(self, reason: str) -> None:
        super().__init__(scrub(reason)[:ERROR_CHARS])


@dataclass(frozen=True, slots=True)
class SearchAnswer:
    """What one search found."""

    offers: tuple[Offer, ...]  # in the order of the answer, the cheapest first
    results: int  # itineraries in the answer, those without an offer included
    skipped: int  # itineraries that break the format
    hidden_city: int  # itineraries left out because their last flight would have to be skipped
    next_price: int | None = None  # a full list goes on from this price; None when the list held everything


# ---- requests ------------------------------------------------------------------------------------


def _message(method: str, params: Mapping[str, Any] | None = None, request_id: int | None = None) -> str:
    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        message["id"] = request_id
    if params is not None:
        message["params"] = params
    return json.dumps(message, separators=(",", ":"))


def initialize_body(request_id: int) -> str:
    client = {"name": "skywatch", "version": "1.0"}
    params = {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": client}
    return _message("initialize", params, request_id)


def initialized_body() -> str:
    """The notification that ends the opening of a session. It has no id and gets no answer."""
    return _message("notifications/initialized")


def search_body(request_id: int, arguments: Mapping[str, Any]) -> str:
    return _message("tools/call", {"name": SEARCH_TOOL, "arguments": arguments}, request_id)


def search_arguments(
    origins: Sequence[str], airports: Sequence[str], window: SearchWindow, *, self_transfer: bool
) -> dict[str, Any]:
    """The arguments of `search-flight`: round trips of one adult in economy, priced in USD, the cheapest first."""
    arguments: dict[str, Any] = {
        "flyFrom": ",".join(origins),
        "flyTo": ",".join(airports),
        "departureDate": _day(window.depart_from),
        "departureDateTo": _day(window.depart_to),
        "nights_in_dst_from": window.nights_min,
        "nights_in_dst_to": window.nights_max,
        "adults": 1,
        "cabinClass": "M",
        "currency": "USD",
        "sort": "price",
    }
    if window.return_from is not None and window.return_to is not None:
        arguments["returnDate"] = _day(window.return_from)
        arguments["returnDateTo"] = _day(window.return_to)
    if window.depart_weekday is not None:
        arguments["fly_days"] = _weekday(window.depart_weekday)
    if window.return_weekday is not None:
        arguments["ret_fly_days"] = _weekday(window.return_weekday)
    if window.depart_hour_from:
        arguments["dtime_from"] = window.depart_hour_from
    if window.return_hour_to is not None:
        arguments["ret_dtime_to"] = window.return_hour_to
    if window.max_hours is not None:
        arguments["max_fly_duration"] = window.max_hours
    if window.price_from is not None:
        arguments["price_from"] = window.price_from
    if not self_transfer:  # both are allowed unless the request says otherwise
        arguments["allow_self_transfer"] = False
        arguments["allow_diff_airport_connection"] = False
    return arguments


def _day(value: date) -> str:
    return value.strftime("%d/%m/%Y")


def _weekday(value: int) -> str:
    """date.weekday() counts from Monday = 0, the source from Sunday = 0."""
    return str((value + 1) % 7)


# ---- answers -------------------------------------------------------------------------------------


def is_page(text: str) -> bool:
    """An HTML page instead of an answer: a bot check or an error page of a proxy."""
    return text.lstrip("\ufeff \t\r\n")[:1] == "<"


def parse_result(text: str, request_id: int) -> Mapping[str, Any]:
    """The `result` object of the answer to this request; WireError when there is none or it reports a failure."""
    for message in _messages(text):
        if not isinstance(message, Mapping) or message.get("id") != request_id:
            continue  # another message of the stream, such as a notification
        error = message.get("error")
        if isinstance(error, Mapping):
            raise WireError(f"JSON-RPC error {error.get('code')}: {error.get('message')}")
        result = message.get("result")
        if not isinstance(result, Mapping):
            raise WireError("answer without a result")
        if result.get("isError"):
            raise WireError(f"the search failed: {_first_text(result)}")
        return result
    raise WireError("no answer to this request" if text.strip() else "empty answer")


def protocol_version(result: Mapping[str, Any]) -> str:
    """The protocol version the server chose in its answer to `initialize`."""
    version = result.get("protocolVersion")
    if not isinstance(version, str) or not version:
        raise WireError("answer to initialize without a protocol version")
    return version


def parse_search(text: str, request_id: int) -> SearchAnswer:
    """The offers of the answer to a search.

    An itinerary that breaks the format is skipped and counted, and so is a hidden-city ticket. WireError when
    the answer reports a failure, is in another currency than USD, or holds itineraries of which none can be read.
    """
    content = parse_result(text, request_id).get("structuredContent")
    if not isinstance(content, Mapping):
        raise WireError("answer without structured content")
    if content.get("error") is not None:
        raise WireError(f"the search failed: {content['error']}")
    itineraries = content.get("itineraries")
    if not isinstance(itineraries, list):
        raise WireError("answer without a list of itineraries")
    if itineraries and content.get("currency") != "USD":
        raise WireError(f"prices in {content.get('currency')} instead of USD")
    offers: list[Offer] = []
    prices: list[int] = []
    skipped = hidden_city = 0
    reason = ""
    for itinerary in itineraries:
        try:
            offer = _offer(itinerary)
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            skipped += 1
            reason = reason or f"{type(exc).__name__}: {exc}"
            continue
        prices.append(offer.price_usd)
        if _is_hidden_city(itinerary):
            hidden_city += 1
        else:
            offers.append(offer)
    if itineraries and skipped == len(itineraries):
        raise WireError(f"no readable itinerary; the first one: {reason}")
    next_price = _next_price(prices) if len(itineraries) >= MAX_RESULTS else None
    return SearchAnswer(tuple(offers), len(itineraries), skipped, hidden_city, next_price)


def _next_price(prices: Sequence[int]) -> int:
    """Where the next page of a full list begins: at its highest price, which more trips can have than it shows, or
    one dollar above when all of them cost the same, so that every page gets further."""
    return max(prices) if max(prices) > min(prices) else max(prices) + 1


def _messages(text: str) -> Iterator[Any]:
    """The JSON values of the body: the body itself, or the data of each event when it is an event stream."""
    if text.lstrip("\ufeff \t\r\n")[:1] in ("{", "["):
        payloads = [text.lstrip("\ufeff")]
    else:
        payloads = list(_events(text))
    for payload in payloads:
        try:
            yield json.loads(payload)
        except (ValueError, RecursionError):
            continue


def _events(text: str) -> Iterator[str]:
    """The data of every event of an event stream: its `data` lines, joined; an empty line ends the event."""
    data: list[str] = []
    for line in (*_LINE_END.split(text), ""):
        if not line:
            if data:
                yield "\n".join(data)
            data = []
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))


def _first_text(result: Mapping[str, Any]) -> str:
    content = result.get("content")
    for part in content if isinstance(content, list) else ():
        if isinstance(part, Mapping) and isinstance(part.get("text"), str):
            return str(part["text"])
    return "no reason given"


def _offer(raw: Any) -> Offer:
    if raw["tripType"] != "return":
        raise ValueError(f"not a round trip: {raw['tripType']!r}")
    price = raw["price"]
    if isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price):
        raise ValueError(f"not a price: {price!r}")
    link = raw.get("bookingUrl")
    return Offer(
        price_usd=math.floor(price + 0.5),
        outbound=_flight(raw["outbound"]),
        inbound=_flight(raw["inbound"]),
        bags=_bags(raw.get("baggage")),
        link=link if is_booking_link(link) else None,
    )


def _is_hidden_city(raw: Any) -> bool:
    """A ticket to another airport whose last flight you would have to skip, which airlines forbid.

    The source sells such tickets, shows only the flights to be taken and does not say so. Its id gives them away:
    it names every flight of the tickets, joined by '|', so it has more parts than there are flights to take.
    """
    ident = raw.get("id")
    flights = len(raw["outbound"]["segments"]) + len(raw["inbound"]["segments"])
    return isinstance(ident, str) and len(ident.split("|")) > flights


def _flight(raw: Any) -> Flight:
    """One direction; its ends, stops and airlines come from its segments."""
    segments = raw["segments"]
    if not isinstance(segments, list) or not segments:
        raise ValueError("a direction without segments")
    first, last = segments[0], segments[-1]
    seconds = raw["durationSeconds"]
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise ValueError(f"not a travel time: {seconds!r}")
    return Flight(
        origin=first["from"],
        dest=last["to"],
        departs=_local_minute(first["departureTime"]),
        arrives=_local_minute(last["arrivalTime"]),
        minutes=math.ceil(seconds / 60),
        stops=tuple(_stop(a["to"], b["from"]) for a, b in zip(segments, segments[1:])),
        airlines=tuple(dict.fromkeys(name for name in map(_airline, segments) if name)),
    )


def _stop(arrives_at: str, leaves_from: str) -> str:
    return arrives_at if arrives_at == leaves_from else f"{arrives_at}/{leaves_from}"


def _airline(segment: Any) -> str:
    """The airline's name, else its code; "" when the answer states neither. A text that is too long for a name or
    holds a web address does not count: mail and chat programs would turn the address into a link."""
    for key in ("carrierName", "carrier"):
        value = segment.get(key)
        name = " ".join(value.split()) if isinstance(value, str) else ""
        if 0 < len(name) <= NAME_CHARS and name.isprintable() and not _WEB_ADDRESS.search(name):
            return name
    return ""


def _local_minute(value: Any) -> str:
    """'2027-04-08T23:10' of '2027-04-08T23:10:00', a local time without a zone."""
    match = _LOCAL_TIME.fullmatch(value)
    if match is None:
        raise ValueError(f"not a local time: {value!r}")
    return match[1]


def _bags(raw: Any) -> Bags | None:
    """What the price includes; None when the answer does not say it in full."""
    try:
        return Bags(raw["personalItem"], raw["cabinBag"], raw["checkedBag"])
    except (KeyError, TypeError, ValueError):
        return None
