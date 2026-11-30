"""HTTP plumbing (ARCHITECTURE.md §5.6): retries, Retry-After, auth stop, limiter, latency. skywatch.ingest.http."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import httpx
import pytest

from skywatch.config import load_settings
from skywatch.ingest.http import (
    JITTER_MAX_SECONDS,
    FetchResult,
    ProviderClient,
    RateLimiter,
    parse_retry_after,
    scrub,
)
from skywatch.telemetry import TelemetryRecorder

URL = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
STARTED = datetime(2026, 11, 29, 18, 0, 7, tzinfo=UTC)


class VClock:
    """Virtual monotonic clock: ``sleep`` advances it instantly and logs the delay."""

    def __init__(self) -> None:
        self.t = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += max(0.0, seconds)
        await asyncio.sleep(0)


Responder = Callable[[httpx.Request, int], httpx.Response]


def run_requests(
    responder: Responder,
    *,
    n: int = 1,
    max_retries: int = 4,
    rpm: float = 120,
    latency_s: float = 0.0,
    validate: Callable[[Any], str | None] | None = None,
    breaker: int = 12,
) -> tuple[list[FetchResult], ProviderClient, TelemetryRecorder, list[httpx.Request], VClock]:
    clock = VClock()
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        clock.t += latency_s
        return responder(request, len(calls))

    telemetry = TelemetryRecorder(load_settings(), previous=None, started_at=STARTED, mode="live")

    async def go() -> tuple[list[FetchResult], ProviderClient]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            pc = ProviderClient(
                provider="travelpayouts",
                client=client,
                telemetry=telemetry,
                limiter=RateLimiter(rpm, clock=clock, sleep=clock.sleep),
                concurrency=4,
                max_retries=max_retries,
                backoff_base=1.0,
                backoff_max=30.0,
                sleep=clock.sleep,
                clock=clock,
                rng=random.Random(42),
                secrets=("s3cret-token",),
                breaker_threshold=breaker,
            )
            out = []
            for _ in range(n):
                out.append(
                    await pc.get_json(URL, {"origin": "JFK"}, endpoint="prices_for_dates", origin="JFK", validate=validate)
                )
            return out, pc

    results, pc = asyncio.run(go())
    return results, pc, telemetry, calls, clock


def ok_json(payload: Any = None) -> httpx.Response:
    return httpx.Response(200, json=payload if payload is not None else {"success": True, "data": []})


def test_success_records_latency_and_attempts() -> None:
    results, pc, tel, calls, _ = run_requests(lambda r, i: ok_json(), latency_s=0.25)
    (res,) = results
    assert res.ok and res.attempts == 1 and res.status_code == 200 and res.payload == {"success": True, "data": []}
    assert res.latency_ms == pytest.approx(250.0)
    snap = tel.interim()
    assert snap["requests"] == {"total": 1, "ok": 1, "errors": 0, "http_429": 0, "retries": 0}
    assert snap["latency_ms"]["p50"] == 250 and snap["status"] == "HEALTHY"
    assert len(calls) == 1 and pc.requests == 1


def test_retry_on_429_honours_retry_after_and_halves_limiter() -> None:
    def responder(req: httpx.Request, i: int) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "3"}) if i == 1 else ok_json()

    results, pc, tel, calls, _ = run_requests(responder)
    (res,) = results
    assert res.ok and res.attempts == 2 and res.http_429 == 1
    assert len(calls) == 2
    assert len(pc.sleeps) == 1 and 3.0 <= pc.sleeps[0] <= 3.0 + JITTER_MAX_SECONDS
    assert pc.limiter.rpm == 60  # halved after the 429
    counts = tel.interim()["requests"]
    assert counts == {"total": 1, "ok": 1, "errors": 0, "http_429": 1, "retries": 1}
    assert tel.interim()["status"] == "DEGRADED"  # any 429 degrades the run (§15)


def test_retry_on_429_uses_rate_limit_reset_header_when_no_retry_after() -> None:
    def responder(req: httpx.Request, i: int) -> httpx.Response:
        return httpx.Response(429, headers={"X-Rate-Limit-Reset": "7"}) if i == 1 else ok_json()

    results, pc, *_ = run_requests(responder)
    assert results[0].ok and 7.0 <= pc.sleeps[0] <= 7.0 + JITTER_MAX_SECONDS


def test_retry_on_5xx_with_exponential_backoff() -> None:
    def responder(req: httpx.Request, i: int) -> httpx.Response:
        return httpx.Response(503 if i == 1 else 502) if i <= 2 else ok_json()

    results, pc, tel, calls, _ = run_requests(responder)
    assert results[0].ok and results[0].attempts == 3 and len(calls) == 3
    assert 1.0 <= pc.sleeps[0] <= 1.0 + JITTER_MAX_SECONDS
    assert 2.0 <= pc.sleeps[1] <= 2.0 + JITTER_MAX_SECONDS
    assert pc.limiter.rpm == 120  # only 429s slow the limiter down
    assert tel.interim()["requests"]["retries"] == 2


def test_retries_are_capped_and_backoff_is_bounded() -> None:
    results, pc, tel, calls, _ = run_requests(lambda r, i: httpx.Response(500), max_retries=6)
    (res,) = results
    assert not res.ok and res.attempts == 7 and len(calls) == 7 and res.error == "HTTP 500"
    assert [round(s) for s in pc.sleeps] == [1, 2, 4, 8, 16, 30]  # min(30, 2^k) + jitter
    assert tel.interim()["requests"] == {"total": 1, "ok": 0, "errors": 1, "http_429": 0, "retries": 6}


def test_no_retry_on_400() -> None:
    results, pc, tel, calls, _ = run_requests(lambda r, i: httpx.Response(400, json={"error": "bad"}))
    assert not results[0].ok and results[0].attempts == 1 and results[0].error == "HTTP 400"
    assert len(calls) == 1 and pc.sleeps == [] and not pc.stopped


def test_auth_failure_stops_the_provider() -> None:
    results, pc, tel, calls, _ = run_requests(lambda r, i: httpx.Response(401), n=3)
    first, second, third = results
    assert not first.ok and first.error == "auth (HTTP 401)" and first.attempts == 1
    assert second.skipped and third.skipped and second.error == "auth"
    assert len(calls) == 1  # nothing sent after the 401
    assert pc.stopped and pc.stop_reason == "auth"
    assert tel.interim()["requests"]["total"] == 1


def test_forbidden_also_stops() -> None:
    results, pc, _, calls, _ = run_requests(lambda r, i: httpx.Response(403), n=2)
    assert pc.stopped and results[1].skipped and len(calls) == 1


def test_network_errors_are_retried() -> None:
    def responder(req: httpx.Request, i: int) -> httpx.Response:
        if i == 1:
            raise httpx.ConnectError("connection refused", request=req)
        if i == 2:
            raise httpx.ReadTimeout("timed out", request=req)
        return ok_json()

    results, pc, *_ = run_requests(responder)
    assert results[0].ok and results[0].attempts == 3 and len(pc.sleeps) == 2


def test_validator_failure_is_not_retried() -> None:
    results, pc, tel, calls, _ = run_requests(
        lambda r, i: ok_json({"success": False, "error": "bad params"}),
        validate=lambda p: "provider error" if p.get("success") is False else None,
    )
    assert not results[0].ok and results[0].error == "provider error" and len(calls) == 1


def test_invalid_json_is_an_error() -> None:
    results, *_ = run_requests(lambda r, i: httpx.Response(200, text="<html>oops</html>"))
    assert not results[0].ok and results[0].error == "invalid JSON"


def test_circuit_breaker_opens_after_consecutive_failures() -> None:
    results, pc, _, calls, _ = run_requests(lambda r, i: httpx.Response(404), n=5, breaker=3)
    assert [r.skipped for r in results] == [False, False, False, True, True]
    assert pc.circuit_open and len(calls) == 3


def test_limiter_paces_requests_and_halving_floors_at_10_rpm() -> None:
    clock = VClock()

    async def go() -> RateLimiter:
        limiter = RateLimiter(120, clock=clock, sleep=clock.sleep)
        for _ in range(3):
            await limiter.acquire()
        return limiter

    limiter = asyncio.run(go())
    assert clock.sleeps == pytest.approx([0.5, 0.5])  # 60 / 120 rpm
    for _ in range(10):
        limiter.halve()
    assert limiter.rpm == 10 and limiter.interval == 6.0


def test_429_storm_halves_down_to_the_floor() -> None:
    results, pc, tel, *_ = run_requests(lambda r, i: httpx.Response(429), max_retries=5)
    assert not results[0].ok and results[0].http_429 == 6
    assert pc.limiter.rpm == 10
    assert tel.interim()["requests"]["http_429"] == 6


def test_parse_retry_after_variants() -> None:
    now = datetime(2026, 11, 29, 18, 0, 0, tzinfo=UTC)
    assert parse_retry_after(httpx.Headers({"Retry-After": "12"})) == 12.0
    http_date = format_datetime(now + timedelta(seconds=30), usegmt=True)
    assert parse_retry_after(httpx.Headers({"Retry-After": http_date}), now=now) == pytest.approx(30.0)
    assert parse_retry_after(httpx.Headers({"X-Rate-Limit-Reset": "4"})) == 4.0
    assert parse_retry_after(httpx.Headers({"Retry-After": "garbage"})) is None
    assert parse_retry_after(httpx.Headers({})) is None


def test_errors_never_leak_secrets() -> None:
    assert scrub("GET https://serpapi.com/search.json?api_key=abc123&engine=x failed") == (
        "GET https://serpapi.com/search.json?api_key=***&engine=x failed"
    )
    assert scrub("token s3cret-token rejected", ("s3cret-token",)) == "token *** rejected"
