"""The HTTP client of one run (ARCHITECTURE.md §5.9).

The only module of ingestion that imports httpx. One HttpClient owns one httpx.Client and its in-memory
cookie jar. It sends one JSON POST at a time, with no retries and no back-off, and it never raises for a
transport failure: such a request ends in an HttpResult without a status and with a scrubbed error text.
A blocking status or a redirect ends the request at its headers, whatever happens to the body.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

import httpx

BLOCK_STATUSES = frozenset({401, 403, 429})
JSON_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
SESSION_HEADER = "mcp-session-id"
SCRUB_CHARS = 2000  # a server can answer with a whole page of error text

_URL = re.compile(r"(?:[A-Za-z][A-Za-z0-9+.-]*://|\b[Ww]{3}\.)[^\s'\"<>]*")
_QUERY = re.compile(r"\?[^\s'\"<>]*")


@dataclass(frozen=True, slots=True)
class HttpResult:
    """The end of one request: a response, or no response and an error text."""

    status: int | None  # None: no complete response (timeout, answer deadline, connection or other transport error)
    text: str  # body as UTF-8 with replacement; "" without a complete response, and for 401, 403, 429 and 3xx
    location: str | None  # Location of a 3xx without its query string, else None
    latency_ms: int  # from sending to the end of the body (to the headers for 401, 403, 429 and 3xx) or to the failure
    error: str | None  # exception name and scrubbed message; None when a response arrived
    session_id: str | None = None  # the session header of a complete response


class _EndsAtHeaders(Exception):
    """Raised by the response hook for an answer whose headers say everything: a blocking status or a redirect."""

    def __init__(self, status: int, location: str | None) -> None:
        super().__init__(status)
        self.status = status
        self.location = location


class HttpClient:
    """The HTTP client of one run: one httpx.Client that starts empty and is closed with the run."""

    def __init__(
        self,
        *,
        base_url: str,
        user_agent: str,
        timeout_seconds: float,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._url = base_url
        self._timeout_seconds = timeout_seconds
        self._clock = clock
        self._client = httpx.Client(
            headers={"user-agent": user_agent, **JSON_HEADERS},
            timeout=timeout_seconds,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
            event_hooks={"response": [_end_at_headers]},
        )

    def post_json(self, body: str, headers: Mapping[str, str] | None = None) -> HttpResult:
        """Sends one JSON POST to the base URL and reads the whole answer, or abandons it at the answer deadline.

        A blocking status and a redirect count from their headers on, so a body that stalls, breaks off or does
        not decode cannot hide them. For any other answer a timeout, the deadline and every other httpx.HTTPError
        end in a result without a status. Any other exception is a bug and propagates.
        """
        start = self._clock()
        try:
            with self._client.stream("POST", self._url, content=body, headers=dict(headers or {})) as response:
                content = self._read_body(response, start)
        except _EndsAtHeaders as end:
            return HttpResult(end.status, "", end.location, _elapsed_ms(start, self._clock()), None)
        except httpx.HTTPError as exc:
            name, message = type(exc).__name__, scrub(str(exc))
            return _failed(_elapsed_ms(start, self._clock()), f"{name}: {message}" if message else name)
        latency_ms = _elapsed_ms(start, self._clock())
        if content is None:
            return _failed(latency_ms, f"DeadlineExceeded: answer not complete after {self._timeout_seconds:g} s")
        return HttpResult(
            status=response.status_code,
            text=content.decode("utf-8", errors="replace"),
            location=None,
            latency_ms=latency_ms,
            error=None,
            session_id=response.headers.get(SESSION_HEADER),
        )

    def _read_body(self, response: httpx.Response, start: float) -> bytes | None:
        """The decoded body, or None when it is not complete timeout_seconds after sending."""
        # The deadline is checked on each chunk as it arrives, before content decoding, because a compressed
        # body can arrive in several chunks before its decoder gives out a first byte. A transport that builds
        # its responses from bytes, such as a mock transport, hands over a body that httpx has already read
        # and decoded; that body is one chunk.
        read_raw = not response.is_stream_consumed
        data = bytearray()
        for chunk in response.iter_raw() if read_raw else response.iter_bytes():
            data += chunk
            if self._is_late(start):
                return None
        if self._is_late(start):  # the end of a body can arrive long after its last chunk
            return None
        if read_raw:
            # httpx undoes the content encoding (gzip, deflate) of the complete body.
            return httpx.Response(response.status_code, headers=response.headers, content=bytes(data)).content
        return bytes(data)

    def _is_late(self, start: float) -> bool:
        return self._clock() - start >= self._timeout_seconds

    def close(self) -> None:
        """Closes the httpx.Client: its connections end and its cookies are gone."""
        self._client.close()

    def __enter__(self) -> HttpClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def scrub(text: str) -> str:
    """An error text as it can be logged and stored: its first SCRUB_CHARS characters on one line, without URLs, query
    strings and what UTF-8 cannot encode."""
    text = text[:SCRUB_CHARS].encode("utf-8", errors="ignore").decode("utf-8")
    return " ".join(_QUERY.sub("", _URL.sub("", text)).split())


def _failed(latency_ms: int, error: str) -> HttpResult:
    return HttpResult(status=None, text="", location=None, latency_ms=latency_ms, error=error)


def _elapsed_ms(start: float, end: float) -> int:
    return round((end - start) * 1000)


def _end_at_headers(response: httpx.Response) -> None:
    """The response hook of the client. It raises for 401, 403, 429 and every 3xx, with the Location of a 3xx.

    httpx calls it before it builds the target of a redirect, which fails for a Location that is no valid URL,
    and closes the response when it raises.
    """
    status = response.status_code
    if 300 <= status < 400:
        location = response.headers.get("location")
        raise _EndsAtHeaders(status, None if location is None else location.partition("?")[0])
    if status in BLOCK_STATUSES:
        raise _EndsAtHeaders(status, None)
