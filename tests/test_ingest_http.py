"""The HTTP client of one run (ARCHITECTURE.md §5.9). skywatch.ingest.http.

Most tests use httpx.MockTransport and a clock that only the test moves, so no test sleeps. A server on loopback
shows what a mock transport cannot: proxy variables, the log of the network layer, a connection that breaks off.
"""

from __future__ import annotations

import dataclasses
import gzip
import logging
import socketserver
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler

import httpx
import pytest

from skywatch.ingest.http import SCRUB_CHARS, HttpClient, HttpResult, scrub

BASE_URL = "https://fares.example.test/mcp"
USER_AGENT = "SkyWatch/1.0 (personal flight-deal monitor)"
BODY = '{"jsonrpc":"2.0","id":10,"method":"tools/call"}'
ANSWER = 'event: message\r\ndata: {"jsonrpc":"2.0","id":10,"result":{}}\r\n\r\n'
DEADLINE = "DeadlineExceeded: answer not complete after 60 s"
ELSEWHERE = "https://fares.example.test/check?continue=https://fares.example.test/mcp&q=EgQ"

Handler = Callable[[httpx.Request], httpx.Response]


class FakeClock:
    """A monotonic clock that moves only when a test or a fake body moves it."""

    def __init__(self) -> None:
        self.now = 5000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class Trickle(httpx.SyncByteStream):
    """A body in pieces; the clock moves by `gap` seconds before each piece and by `tail` before the end."""

    def __init__(self, clock: FakeClock, pieces: list[bytes], gap: float, tail: float = 0) -> None:
        self.clock, self.pieces, self.gap, self.tail = clock, pieces, gap, tail
        self.delivered = 0
        self.closed = False

    def __iter__(self) -> Iterator[bytes]:
        for piece in self.pieces:
            self.clock.advance(self.gap)
            self.delivered += 1
            yield piece
        self.clock.advance(self.tail)

    def close(self) -> None:
        self.closed = True


class Broken(httpx.SyncByteStream):
    """A body whose connection breaks after the first piece."""

    def __iter__(self) -> Iterator[bytes]:
        yield b"event: mess"
        raise httpx.ReadError("[Errno 54] Connection reset by peer")


def client_for(handler: Handler, clock: FakeClock | None = None, *, timeout_seconds: float = 60) -> HttpClient:
    return HttpClient(
        base_url=BASE_URL,
        user_agent=USER_AGENT,
        timeout_seconds=timeout_seconds,
        transport=httpx.MockTransport(handler),
        clock=clock or FakeClock(),
    )


def post(handler: Handler, clock: FakeClock | None = None, *, timeout_seconds: float = 60) -> HttpResult:
    with client_for(handler, clock, timeout_seconds=timeout_seconds) as client:
        return client.post_json(BODY)


def complete(status: int = 200, text: str = ANSWER, latency_ms: int = 0) -> HttpResult:
    return HttpResult(status=status, text=text, location=None, latency_ms=latency_ms, error=None)


def failed(latency_ms: int, error: str) -> HttpResult:
    return HttpResult(status=None, text="", location=None, latency_ms=latency_ms, error=error)


@contextmanager
def loopback(
    status: int = 200, body: str = ANSWER, *, length: int | None = None, hang_up: bool = False, **headers: str
) -> Iterator[tuple[str, list[dict[str, str]]]]:
    """A real server on loopback that gives every request this answer: its URL and the headers of its requests.

    With a `length` above that of the body the rest never comes: the server waits, or hangs up.
    """
    seen: list[dict[str, str]] = []

    class Server(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["content-length"]))
            seen.append({name.lower(): value for name, value in self.headers.items()})
            self.send_response(status)
            self.send_header("content-length", str(len(body) if length is None else length))
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            self.wfile.write(body.encode("ascii"))
            self.close_connection = hang_up

        def log_message(self, format: str, *args: object) -> None:
            pass

    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Server) as server:
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}/mcp", seen
        finally:
            server.shutdown()
            thread.join()


def real_client(url: str) -> HttpClient:
    return HttpClient(base_url=url, user_agent=USER_AGENT, timeout_seconds=5)


# ---- the request ---------------------------------------------------------------------------------------


def test_a_request_is_a_json_post_to_the_base_url_with_these_headers_and_no_others() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=ANSWER)

    assert post(handler) == complete()
    [request] = seen
    assert (request.method, str(request.url), request.content) == ("POST", BASE_URL, BODY.encode("ascii"))
    headers = dict(request.headers.multi_items())
    assert headers.pop("accept-encoding").startswith("gzip, deflate")  # httpx adds what else it can decode
    assert headers == {
        "accept": "application/json, text/event-stream",
        "connection": "keep-alive",
        "content-length": "47",
        "content-type": "application/json",
        "host": "fares.example.test",
        "user-agent": "SkyWatch/1.0 (personal flight-deal monitor)",
    }


def test_the_headers_of_one_request_are_added_to_it_alone() -> None:
    seen: list[list[str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append([request.headers.get(name) for name in ("mcp-protocol-version", "mcp-session-id", "accept")])
        return httpx.Response(200, text=ANSWER)

    with client_for(handler) as client:
        client.post_json(BODY, {"mcp-protocol-version": "2025-06-18", "mcp-session-id": "s-1"})
        client.post_json(BODY)
    accept = "application/json, text/event-stream"
    assert seen == [["2025-06-18", "s-1", accept], [None, None, accept]]


def test_timeout_seconds_applies_to_connecting_sending_reading_and_the_pool() -> None:
    timeouts: list[object] = []

    def handler(request: httpx.Request) -> httpx.Response:
        timeouts.append(request.extensions["timeout"])
        return httpx.Response(200, text=ANSWER)

    post(handler)
    assert timeouts == [{"connect": 60, "read": 60, "write": 60, "pool": 60}]


def test_a_cookie_lives_as_long_as_its_client() -> None:
    cookies: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        cookies.append(request.headers.get("cookie"))
        return httpx.Response(200, headers={"set-cookie": "sid=abc; Path=/; Max-Age=31536000; Secure"}, text=ANSWER)

    with client_for(handler) as client:
        client.post_json(BODY)
        client.post_json(BODY)
    with client_for(handler) as client:
        client.post_json(BODY)
    assert cookies == [None, "sid=abc", None]


def test_the_log_of_a_run_holds_neither_a_cookie_nor_the_session_id(caplog: pytest.LogCaptureFixture) -> None:
    from skywatch.run import _configure_logging

    for name in (None, "skywatch", "httpx", "httpcore"):
        caplog.set_level(logging.DEBUG, logger=name)  # caplog gives every logger its level back after the test
    _configure_logging("DEBUG")
    with loopback(set_cookie="sid=topsecret; Path=/", mcp_session_id="session-42") as (url, seen):
        with real_client(url) as client:
            results = [client.post_json(BODY, {"mcp-session-id": "session-42"}) for _ in range(2)]
    assert [request.get("cookie") for request in seen] == [None, "sid=topsecret"]
    assert not [word for word in ("topsecret", "session-42", url) if word in caplog.text]
    assert "topsecret" not in repr(results)


def test_proxy_variables_in_the_environment_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")  # nothing listens there
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    with loopback() as (url, seen), real_client(url) as client:
        assert client.post_json(BODY).status == 200
    assert len(seen) == 1


# ---- answers that count from their headers on ----------------------------------------------------------


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_is_returned_not_followed_and_its_location_loses_the_query(status: int) -> None:
    urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return httpx.Response(status, headers={"location": ELSEWHERE}, text="<html>moved</html>")

    assert post(handler) == HttpResult(status, "", "https://fares.example.test/check", latency_ms=0, error=None)
    assert urls == [BASE_URL]


@pytest.mark.parametrize(
    ("location", "kept"),
    [
        ("/check?continue=x&q=EgQ", "/check"),
        ("/check", "/check"),
        ("mailto:owner@example.test", "mailto:owner@example.test"),
        ("https://fares.example.test:port/x?q=EgQ", "https://fares.example.test:port/x"),
        ("https://[::1/x", "https://[::1/x"),
        (None, None),
    ],
)
def test_a_redirect_counts_whatever_its_location_is(location: str | None, kept: str | None) -> None:
    # httpx builds the target of a redirect even when it does not follow it, and raises for some of these.
    headers = {} if location is None else {"location": location}
    result = post(lambda request: httpx.Response(302, headers=headers))
    assert result == HttpResult(302, "", kept, latency_ms=0, error=None)


@pytest.mark.parametrize("status", [302, 401, 403, 429])
@pytest.mark.parametrize("body", ["breaks off", "arrives too slowly", "does not decompress"])
def test_a_blocking_status_and_a_redirect_do_not_wait_for_the_body(status: int, body: str) -> None:
    # The source says stop in the headers, so a body that never completes must not turn that into a failure.
    clock = FakeClock()
    slow = Trickle(clock, [b"x"] * 10, gap=10)
    headers = {"location": ELSEWHERE, **({"content-encoding": "gzip"} if body == "does not decompress" else {})}
    stream = Broken() if body == "breaks off" else slow
    result = post(lambda request: httpx.Response(status, headers=headers, stream=stream), clock)
    location = "https://fares.example.test/check" if status == 302 else None
    assert result == HttpResult(status, "", location, latency_ms=0, error=None)
    if stream is slow:
        assert (slow.delivered, slow.closed) == (0, True)


@pytest.mark.parametrize("status", [302, 403])
def test_on_a_real_connection_the_missing_body_of_such_an_answer_is_not_awaited(status: int) -> None:
    with loopback(status, "", length=1000, location="/check?q=EgQ") as (url, seen), real_client(url) as client:
        result = client.post_json(BODY)
    assert (result.status, result.text, result.error) == (status, "", None)
    assert result.location == ("/check" if status == 302 else None)
    assert len(seen) == 1


# ---- complete answers ----------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [200, 202, 400, 404, 500, 502, 503])
@pytest.mark.parametrize("text", ["busy", ""], ids=["with a body", "empty"])
def test_any_other_status_comes_back_with_its_body_after_one_request(status: int, text: str) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(status, headers={"retry-after": "1", "location": "/check"}, text=text)

    assert post(handler) == complete(status, text)
    assert len(calls) == 1


@pytest.mark.parametrize(("headers", "session_id"), [({"Mcp-Session-Id": "s-1"}, "s-1"), ({}, None)])
def test_the_result_holds_the_session_id_of_the_answer(headers: dict[str, str], session_id: str | None) -> None:
    result = post(lambda request: httpx.Response(200, headers=headers, text=ANSWER))
    assert result == dataclasses.replace(complete(), session_id=session_id)


@pytest.mark.parametrize("headers", [{}, {"content-type": "text/event-stream; charset=ISO-8859-1"}])
def test_the_body_is_read_as_utf8_with_replacement_whatever_charset_it_declares(headers: dict[str, str]) -> None:
    raw = b"\xffLe\xc3\xb3n \xe2\x82\xac\xe2\x82"
    result = post(lambda request: httpx.Response(200, headers=headers, content=raw))
    assert result.text == "\ufffdLe\u00f3n \u20ac\ufffd"


@pytest.mark.parametrize("streamed", [True, False], ids=["streamed", "built from bytes"])
def test_a_compressed_body_comes_back_decoded(streamed: bool) -> None:
    clock = FakeClock()
    data = gzip.compress(ANSWER.encode("utf-8"))
    headers = {"content-encoding": "gzip"}

    def handler(request: httpx.Request) -> httpx.Response:
        if streamed:
            return httpx.Response(200, headers=headers, stream=Trickle(clock, [data[:7], data[7:]], gap=1))
        clock.advance(2)
        return httpx.Response(200, headers=headers, content=data)

    assert post(handler, clock) == complete(latency_ms=2000)


def test_latency_runs_from_sending_to_the_end_of_the_body() -> None:
    clock = FakeClock()
    stream = Trickle(clock, [b"event", b": x"], gap=0.25, tail=0.1)

    def handler(request: httpx.Request) -> httpx.Response:
        clock.advance(1.234)
        return httpx.Response(200, stream=stream)

    assert post(handler, clock).latency_ms == 1834


# ---- the deadline --------------------------------------------------------------------------------------


def test_a_body_whose_pieces_keep_arriving_past_the_deadline_is_abandoned() -> None:
    clock = FakeClock()
    stream = Trickle(clock, [b"x"] * 10, gap=25)
    assert post(lambda request: httpx.Response(200, stream=stream), clock) == failed(75000, DEADLINE)
    assert (stream.delivered, stream.closed) == (3, True)  # nothing is read after the piece that came too late


@pytest.mark.parametrize(
    ("gap", "tail", "expected"),
    [
        (20, 0, failed(60000, DEADLINE)),
        (19.999, 0, complete(text="abc", latency_ms=59997)),
        (1, 57, failed(60000, DEADLINE)),
        (1, 56.999, complete(text="abc", latency_ms=59999)),
    ],
    ids=["last piece at 60 s", "last piece just before", "end of the body at 60 s", "end of the body just before"],
)
def test_an_answer_has_to_be_complete_before_the_deadline(gap: float, tail: float, expected: HttpResult) -> None:
    clock = FakeClock()
    stream = Trickle(clock, [b"a", b"b", b"c"], gap=gap, tail=tail)
    assert post(lambda request: httpx.Response(200, stream=stream), clock) == expected


@pytest.mark.parametrize("text", [ANSWER, ""], ids=["with a body", "empty"])
@pytest.mark.parametrize(("seconds", "in_time"), [(59, True), (60, False)])
def test_the_time_before_the_headers_counts(seconds: int, in_time: bool, text: str) -> None:
    clock = FakeClock()

    def handler(request: httpx.Request) -> httpx.Response:
        clock.advance(seconds)
        return httpx.Response(200, text=text)

    expected = complete(text=text, latency_ms=59000) if in_time else failed(60000, DEADLINE)
    assert post(handler, clock) == expected


def test_the_deadline_counts_the_pieces_of_a_compressed_body_as_they_arrive() -> None:
    # A gzip body gives no decoded byte before its 10-byte header is in, so a check on decoded bytes would come late.
    clock = FakeClock()
    data = gzip.compress(ANSWER.encode("utf-8"))
    stream = Trickle(clock, [data[i : i + 1] for i in range(len(data))], gap=12)
    headers = {"content-encoding": "gzip"}
    assert post(lambda request: httpx.Response(200, headers=headers, stream=stream), clock) == failed(60000, DEADLINE)
    assert stream.delivered == 5


@pytest.mark.parametrize(("timeout_seconds", "words"), [(45, "45 s"), (60.0, "60 s"), (2.5, "2.5 s")])
def test_the_deadline_error_names_timeout_seconds(timeout_seconds: float, words: str) -> None:
    clock = FakeClock()
    stream = Trickle(clock, [b"x", b"y"], gap=timeout_seconds)
    result = post(lambda request: httpx.Response(200, stream=stream), clock, timeout_seconds=timeout_seconds)
    assert result.error == f"DeadlineExceeded: answer not complete after {words}"


# ---- transport failures --------------------------------------------------------------------------------


def test_a_timeout_gives_no_status_and_an_error_text_without_the_url_and_is_not_retried() -> None:
    clock = FakeClock()
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        clock.advance(60)
        raise httpx.ReadTimeout(f"timed out reading {request.url}", request=request)

    assert post(handler, clock) == failed(60000, "ReadTimeout: timed out reading")
    assert len(calls) == 1


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError("[Errno 61] Connection refused"),
        httpx.ConnectTimeout("timed out"),
        httpx.WriteTimeout("timed out"),
        httpx.PoolTimeout("timed out"),
        httpx.LocalProtocolError("Illegal header value"),
        httpx.RemoteProtocolError("Server disconnected without sending a response."),
        httpx.ReadError("[Errno 54] Connection reset by peer"),
    ],
    ids=lambda error: type(error).__name__,
)
def test_every_transport_failure_gives_no_status_and_names_the_exception(error: httpx.HTTPError) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    assert post(handler) == failed(0, f"{type(error).__name__}: {error}")


@pytest.mark.parametrize("message", ["", "https://fares.example.test/mcp?hl=en-US"])
def test_an_error_without_words_is_named_alone(message: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(message)

    assert post(handler).error == "ReadTimeout"


def test_a_body_that_breaks_off_is_no_answer() -> None:
    result = post(lambda request: httpx.Response(200, stream=Broken()))
    assert result == failed(0, "ReadError: [Errno 54] Connection reset by peer")
    with loopback(200, "event: mess", length=1000, hang_up=True) as (url, _), real_client(url) as client:
        result = client.post_json(BODY)
    assert (result.status, result.text) == (None, "")
    assert result.error is not None and result.error.startswith("RemoteProtocolError: ")


def test_a_body_that_does_not_decompress_is_no_answer() -> None:
    clock = FakeClock()
    stream = Trickle(clock, [b"not gzip"], gap=1)
    result = post(lambda request: httpx.Response(200, headers={"content-encoding": "gzip"}, stream=stream), clock)
    assert (result.status, result.text, result.latency_ms) == (None, "", 1000)
    assert result.error is not None and result.error.startswith("DecodingError: ")


def test_an_exception_that_is_not_a_transport_failure_propagates() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise ValueError("a bug in the transport")

    with pytest.raises(ValueError, match="a bug in the transport"):
        post(handler)


# ---- the life of a client ------------------------------------------------------------------------------


def test_leaving_the_with_block_closes_the_client_for_good_also_after_an_exception() -> None:
    closed: list[bool] = []
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text=ANSWER))
    transport.close = lambda: closed.append(True)  # type: ignore[method-assign]
    client = HttpClient(base_url=BASE_URL, user_agent=USER_AGENT, timeout_seconds=60, transport=transport)
    with pytest.raises(KeyError), client as entered:
        assert entered is client
        raise KeyError("stop")
    client.close()
    assert closed == [True]
    with pytest.raises(RuntimeError):
        client.post_json(BODY)


# ---- error texts ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "scrubbed"),
    [
        ("[Errno 61] Connection refused", "[Errno 61] Connection refused"),
        ("timed out reading https://fares.example.test/mcp?hl=en-US&gl=US", "timed out reading"),
        ("Error '502 Bad Gateway' for url 'https://fares.example.test/x?a=1'", "Error '502 Bad Gateway' for url ''"),
        ("redirect to http://127.0.0.1:8080/check?continue=x&q=1 (not followed)", "redirect to (not followed)"),
        ("proxy socks5://user:secret@10.0.0.1:1080 refused", "proxy refused"),
        ("HTTPS://FARES.EXAMPLE.TEST/X?Y=1 failed", "failed"),
        ("sign in again at www.fares.example.test/verify, please", "sign in again at please"),
        ("the wwww of it", "the wwww of it"),
        ("POST /mcp?token=abc failed", "POST /mcp failed"),
        ("first line\nsecond  line\t", "first line second line"),
        ("", ""),
    ],
)
def test_scrub_removes_every_url_and_query_string(text: str, scrubbed: str) -> None:
    assert scrub(text) == scrubbed


def test_an_error_text_can_be_stored_whatever_a_server_sends() -> None:
    assert scrub("half a character \ud83d and\nhttps://kiwi.example.test/a?b=1 more") == "half a character and more"
    assert len(scrub("x" * 50_000)) == SCRUB_CHARS
