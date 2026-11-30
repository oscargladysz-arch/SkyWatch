"""Async HTTP plumbing shared by the providers (ARCHITECTURE.md §5.1, §5.6).

* Concurrency: an ``asyncio.Semaphore`` around each attempt (released during backoff sleeps).
* Pacing: ``RateLimiter`` spaces request starts at ``60 / rpm`` seconds and halves its rate after
  every HTTP 429 (floor 10 rpm) for the rest of the run.
* Retries: 429, 5xx, timeouts and network errors are retried up to ``max_retries`` times with
  ``min(backoff_max, base * 2**retry) + jitter(0-250 ms)``; ``Retry-After`` (or Travelpayouts'
  ``X-Rate-Limit-Reset``) is honoured, capped at ``RETRY_AFTER_CAP_SECONDS``.
* 401/403: the client stops (``stopped``/``stop_reason = "auth"``); later calls are skipped without
  touching the network. Other 4xx are not retried.
* A circuit breaker opens after ``BREAKER_THRESHOLD`` consecutive failed requests, so an outage
  cannot burn the whole run on timeouts.
* Every logical request is recorded once in telemetry, with ``latency_ms`` = time spent in HTTP
  exchanges (sleeps excluded), ``attempts`` and ``http_429``.

``sleep`` and ``clock`` are injected (tests never sleep); inject both together.
Error strings never contain URLs or secrets (SerpApi carries its key in the query string).
"""

from __future__ import annotations

import asyncio
import email.utils
import math
import random
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

import httpx

RETRY_AFTER_CAP_SECONDS = 60.0
JITTER_MAX_SECONDS = 0.25
FLOOR_RPM = 10.0
BREAKER_THRESHOLD = 12

Sleep = Callable[[float], Awaitable[None]]
Clock = Callable[[], float]
Validator = Callable[[Any], str | None]


class RequestRecorder(Protocol):
    """The slice of ``TelemetryRecorder`` the HTTP layer needs."""

    def record_request(
        self,
        *,
        provider: str,
        endpoint: str,
        origin: str | None,
        status_code: int | None,
        latency_ms: float,
        ok: bool,
        attempts: int = 1,
        http_429: int = 0,
        error: str | None = None,
    ) -> None: ...


@dataclass(slots=True)
class FetchResult:
    """Outcome of one logical request (after retries)."""

    ok: bool
    payload: Any = None
    status_code: int | None = None
    error: str | None = None
    attempts: int = 0
    http_429: int = 0
    latency_ms: float = 0.0
    skipped: bool = False  # not sent: provider stopped (auth) or circuit open


class RateLimiter:
    """Request pacing (token bucket with burst 1): at most ``rpm`` starts per minute."""

    def __init__(self, rpm: float, *, clock: Clock, sleep: Sleep, floor_rpm: float = FLOOR_RPM) -> None:
        self._floor = float(floor_rpm)
        self._rpm = max(self._floor, float(rpm))
        self._clock = clock
        self._sleep = sleep
        self._next: float | None = None
        self._lock = asyncio.Lock()
        self.halvings = 0

    @property
    def rpm(self) -> float:
        return self._rpm

    @property
    def interval(self) -> float:
        return 60.0 / self._rpm

    def halve(self) -> None:
        self._rpm = max(self._floor, self._rpm / 2.0)
        self.halvings += 1

    async def acquire(self) -> None:
        async with self._lock:
            now = self._clock()
            if self._next is not None and self._next > now:
                await self._sleep(self._next - now)
                now = max(self._clock(), self._next)
            self._next = now + self.interval


def parse_retry_after(headers: httpx.Headers, *, now: datetime | None = None) -> float | None:
    """Seconds to wait from ``Retry-After`` (delta-seconds or HTTP-date) or ``X-Rate-Limit-Reset``."""
    for name in ("Retry-After", "X-Rate-Limit-Reset"):
        raw = headers.get(name)
        if not raw:
            continue
        raw = raw.strip()
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
        try:
            when = email.utils.parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            continue
        if when is None:
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        return max(0.0, (when - (now or datetime.now(UTC))).total_seconds())
    return None


_SECRET_PARAM = re.compile(r"(?i)(api_key|token|access_token)=[^&\s]+")


def scrub(text: str, secrets: Sequence[str] = ()) -> str:
    """Remove secret values and ``key=...`` query fragments from an error string."""
    out = _SECRET_PARAM.sub(r"\1=***", text)
    for s in secrets:
        if s:
            out = out.replace(s, "***")
    return out


class ProviderClient:
    """One provider's HTTP access: pacing, concurrency, retries, auth stop, telemetry."""

    def __init__(
        self,
        *,
        provider: str,
        client: httpx.AsyncClient,
        telemetry: RequestRecorder | None,
        limiter: RateLimiter,
        concurrency: int,
        max_retries: int,
        backoff_base: float,
        backoff_max: float,
        sleep: Sleep,
        clock: Clock,
        rng: random.Random | None = None,
        secrets: Sequence[str] = (),
        breaker_threshold: int = BREAKER_THRESHOLD,
    ) -> None:
        self.provider = provider
        self._client = client
        self._telemetry = telemetry
        self.limiter = limiter
        self._sem = asyncio.Semaphore(max(1, int(concurrency)))
        self._max_retries = max(0, int(max_retries))
        self._base = float(backoff_base)
        self._max = float(backoff_max)
        self._sleep = sleep
        self._clock = clock
        self._rng = rng or random.Random(0)
        self._secrets = tuple(s for s in secrets if s)
        self._breaker_threshold = max(1, int(breaker_threshold))
        self._consecutive_failures = 0
        self.stopped = False
        self.stop_reason: str | None = None
        self.requests = 0  # logical requests sent
        self.failures = 0
        self.sleeps: list[float] = []  # backoff delays (introspection for tests/logging)

    @property
    def circuit_open(self) -> bool:
        return self._consecutive_failures >= self._breaker_threshold

    def _backoff(self, retry_index: int, retry_after: float | None) -> float:
        if retry_after is not None:
            base = min(retry_after, RETRY_AFTER_CAP_SECONDS)
        else:
            base = min(self._max, self._base * math.pow(2, retry_index))
        return base + self._rng.uniform(0.0, JITTER_MAX_SECONDS)

    def _finish(
        self,
        *,
        endpoint: str,
        origin: str | None,
        ok: bool,
        payload: Any,
        status: int | None,
        error: str | None,
        attempts: int,
        http_429: int,
        latency_ms: float,
    ) -> FetchResult:
        self.requests += 1
        if ok:
            self._consecutive_failures = 0
        else:
            self.failures += 1
            self._consecutive_failures += 1
        error = scrub(error, self._secrets) if error else None
        if self._telemetry is not None:
            self._telemetry.record_request(
                provider=self.provider,
                endpoint=endpoint,
                origin=origin,
                status_code=status,
                latency_ms=latency_ms,
                ok=ok,
                attempts=attempts,
                http_429=http_429,
                error=error,
            )
        return FetchResult(
            ok=ok,
            payload=payload if ok else None,
            status_code=status,
            error=error,
            attempts=attempts,
            http_429=http_429,
            latency_ms=latency_ms,
        )

    async def get_json(
        self,
        url: str,
        params: Mapping[str, str],
        *,
        endpoint: str,
        origin: str | None,
        validate: Validator | None = None,
    ) -> FetchResult:
        """GET ``url`` and parse JSON; ``validate(payload)`` may return an error string (no retry)."""
        if self.stopped:
            return FetchResult(ok=False, error=self.stop_reason, skipped=True)
        if self.circuit_open:
            return FetchResult(ok=False, error="circuit open", skipped=True)

        attempts = 0
        http_429 = 0
        latency_ms = 0.0
        status: int | None = None
        error: str | None = None
        while True:
            attempts += 1
            await self.limiter.acquire()
            if self.stopped:  # another request hit 401/403 while this one waited: send nothing more
                if attempts == 1:
                    return FetchResult(ok=False, error=self.stop_reason, skipped=True)
                return self._finish(
                    endpoint=endpoint, origin=origin, ok=False, payload=None, status=status,
                    error=f"{error}; provider stopped (auth)", attempts=attempts - 1, http_429=http_429,
                    latency_ms=latency_ms,
                )
            async with self._sem:
                t0 = self._clock()
                response: httpx.Response | None = None
                failure: Exception | None = None
                try:
                    response = await self._client.get(url, params=dict(params))
                except httpx.TimeoutException as exc:
                    failure = exc
                except httpx.TransportError as exc:
                    failure = exc
                latency_ms += max(0.0, (self._clock() - t0) * 1000.0)

            retry_after: float | None = None
            if response is None:
                status = None
                error = f"network error ({type(failure).__name__})"
                retryable = True
            else:
                status = response.status_code
                if status in (401, 403):
                    self.stopped = True
                    self.stop_reason = "auth"
                    return self._finish(
                        endpoint=endpoint, origin=origin, ok=False, payload=None, status=status,
                        error=f"auth (HTTP {status})", attempts=attempts, http_429=http_429, latency_ms=latency_ms,
                    )
                if status == 429:
                    http_429 += 1
                    self.limiter.halve()
                    retry_after = parse_retry_after(response.headers)
                    error, retryable = "HTTP 429", True
                elif status >= 500:
                    error, retryable = f"HTTP {status}", True
                elif status >= 400:
                    error, retryable = f"HTTP {status}", False
                else:
                    try:
                        payload = response.json()
                    except ValueError:
                        error, retryable = "invalid JSON", False
                    else:
                        problem = validate(payload) if validate else None
                        if problem is None:
                            return self._finish(
                                endpoint=endpoint, origin=origin, ok=True, payload=payload, status=status,
                                error=None, attempts=attempts, http_429=http_429, latency_ms=latency_ms,
                            )
                        error, retryable = problem, False

            if not retryable or attempts > self._max_retries:
                return self._finish(
                    endpoint=endpoint, origin=origin, ok=False, payload=None, status=status,
                    error=error, attempts=attempts, http_429=http_429, latency_ms=latency_ms,
                )
            delay = self._backoff(attempts - 1, retry_after)
            self.sleeps.append(delay)
            await self._sleep(delay)
