"""The search loop of one run against Kiwi.com's public MCP server (ARCHITECTURE.md §5.4, §5.6).

One request at a time with a pause between two requests, no retry of a search, and the end of the run at the first
refusal: HTTP 401, 403 or 429, a redirect or a bot-check page. The clock (monotonic seconds) and sleep are injected,
so tests and the fake source never wait in real time.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, NamedTuple

from ..models import LookupRecord
from ..scoring import round_half_up
from ..trips import misfit
from ..words import plural
from . import wire
from .http import BLOCK_STATUSES, SESSION_HEADER
from .plan import MAX_ROUNDS, Search, follow_ups, planned_searches
from .provider import ProviderState

if TYPE_CHECKING:
    from ..config import Settings
    from ..history.offers import OfferStore
    from ..models import HardStop, Offer, Outcome, StopReason
    from ..trips import Trip, TripContext
    from .http import HttpClient, HttpResult
    from .plan import Answered

PROVIDER_NAME = "kiwi"

_CHALLENGE_WORDS = ("challenge", "captcha")
_CHALLENGE_SCAN_CHARS = 6000


class _Stop(Exception):
    """Ends the loop with this stop reason; `failed` makes the note the last error of the run."""

    def __init__(self, reason: StopReason, note: str | None = None, *, failed: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.note = note
        self.failed = failed


class _Asked(NamedTuple):
    """Who a request is for."""

    trip: Trip | None = None  # None for the two requests that open a session
    search: Search | None = None
    follow_up: bool = False


def hard_stop(result: HttpResult) -> HardStop | None:
    """The sign that the server does not want the requests, None when there is none.

    An HTML page where an answer should be is a bot check. The error page of a gateway (HTTP 5xx) is an error
    like any other, unless it speaks of a challenge.
    """
    status = result.status
    if status is None:
        return None
    if status in BLOCK_STATUSES:
        return "http_block"
    if 300 <= status < 400:
        return "redirect"
    if wire.is_page(result.text):
        head = result.text[:_CHALLENGE_SCAN_CHARS].lower()
        if status < 500 or any(word in head for word in _CHALLENGE_WORDS):
            return "bot_check"
    return None


class KiwiProvider:
    """Asks Kiwi.com for the trips of one run and stores what fits them."""

    name = PROVIDER_NAME

    def __init__(
        self,
        settings: Settings,
        ctx: TripContext,
        client: HttpClient,
        *,
        clock: Callable[[], float],
        sleep: Callable[[float], None],
    ) -> None:
        self.settings = settings
        self.ctx = ctx
        self.client = client
        self.clock = clock
        self.sleep = sleep
        self.state = ProviderState()
        self._report: Callable[[LookupRecord], None] = lambda record: None
        self._started: float | None = None  # when the first request was sent
        self._session: dict[str, str] | None = None  # the headers of the open session
        self._request_id = 0
        self._failures = 0  # failed requests in a row
        self._last_failure: str | None = None

    def run(
        self, trips: Sequence[Trip], store: OfferStore, *, at: str, report: Callable[[LookupRecord], None]
    ) -> ProviderState:
        """Check the trips in this order until a stop rule ends the run; `report` gets a record per request.

        A trip that a stop cuts off keeps the record it had, so the next run begins with it.
        """
        self._report = report
        try:
            for trip in trips:
                self._check(trip, store, at)
            raise _Stop("all_checked")
        except _Stop as stop:
            self.state.stop_reason = stop.reason
            if stop.note is not None:
                self.state.notes.append(stop.note)
            if stop.failed:
                self.state.last_error = stop.note
            elif not self.state.answered:
                self.state.last_error = self._last_failure
                if self._last_failure is None and stop.reason != "all_checked":
                    self.state.last_error = "the run ended before its first search"
        for count, reason in (
            (self.state.skipped, "unexpected format"),
            (self.state.hidden_city, "hidden-city tickets"),
        ):
            if count:
                self.state.notes.append(f"{plural(count, 'itinerary', 'itineraries')} skipped ({reason})")
        return self.state

    # ---- one trip --------------------------------------------------------------------------------

    def _check(self, trip: Trip, store: OfferStore, at: str) -> None:
        """All searches of one trip. It has its answer when every one of them was answered; the first that fails ends it."""
        searches = planned_searches(trip, self.ctx)
        if self.state.searches and self.state.searches + len(searches) > self.settings.kiwi.max_requests_per_run:
            raise _Stop("request_budget")  # the trip would lose its answers in the middle
        fitting: list[Offer] = []
        for number in range(MAX_ROUNDS):
            answers: list[Answered] = []
            for search in searches:
                answer = self._search(_Asked(trip, search, follow_up=number > 0))
                if answer is None:
                    store.put_failure(trip, at)
                    return
                answers.append((search, answer))
                fitting += [offer for offer in answer.offers if misfit(trip, offer, self.ctx) is None]
            searches = follow_ups(trip, answers, fitting, self.ctx)
            if not searches:
                break
        store.put_answer(trip, fitting, at)
        self.state.checked.add(trip.key)
        if fitting:
            self.state.priced.add(trip.key)

    def _search(self, asked: _Asked) -> wire.SearchAnswer | None:
        """The answer to one search; None when it failed."""
        trip, search = asked.trip, asked.search
        assert trip is not None and search is not None
        while self._session is None:
            self._open_session()
        if self.state.searches >= self.settings.kiwi.max_requests_per_run:
            raise _Stop("request_budget")
        arguments = wire.search_arguments(
            search.origins, trip.airports, search.window, self_transfer=trip.self_transfer
        )
        self._request_id += 1
        body = wire.search_body(self._request_id, arguments)
        result = self._send(body, asked, headers=self._session)
        failure = self._failure(result)
        if failure is None:
            try:
                answer = wire.parse_search(result.text, self._request_id)
            except wire.WireError as exc:
                failure = ("invalid", str(exc))
        if failure is not None:
            if result.status == 404:
                self._session = None  # how a server says that it no longer knows the session
            self._record(asked, result, outcome=failure[0], error=failure[1])
            self._failed(failure[1])
            return None
        fitting = [offer for offer in answer.offers if misfit(trip, offer, self.ctx) is None]
        self.state.answered += 1
        self.state.skipped += answer.skipped
        self.state.hidden_city += answer.hidden_city
        self._failures = 0
        self._record(asked, result, outcome="found" if fitting else "empty", results=answer.results, fitting=fitting)
        return answer

    # ---- requests --------------------------------------------------------------------------------

    def _open_session(self) -> None:
        """`initialize` and its notification. A failed `initialize` counts in the error streak; the caller tries again.

        The notification has no answer to read, so its failure only ends the run when it is a hard stop: whether
        the session works shows in the first search.
        """
        self._request_id += 1
        result = self._send(wire.initialize_body(self._request_id), _Asked())
        failure = self._failure(result)
        if failure is None:
            try:
                version = wire.protocol_version(wire.parse_result(result.text, self._request_id))
            except wire.WireError as exc:
                failure = ("invalid", str(exc))
        self._record(_Asked(), result, error=None if failure is None else failure[1])
        if failure is not None:
            self._failed(failure[1])
            return
        headers = {"mcp-protocol-version": version}
        if result.session_id:
            headers[SESSION_HEADER] = result.session_id
        result = self._send(wire.initialized_body(), _Asked(), headers=headers)
        failure = self._failure(result)
        self._record(_Asked(), result, error=None if failure is None else failure[1])
        self._session = headers

    def _send(self, body: str, asked: _Asked, *, headers: dict[str, str] | None = None) -> HttpResult:
        """Send one request after the pause, or end the run: by the time budget before it, by a hard stop after it."""
        kiwi, state = self.settings.kiwi, self.state
        if self._started is None:
            self._started = self.clock()
        else:
            self.sleep(kiwi.min_gap_seconds)
            if self.clock() - self._started >= kiwi.time_budget_seconds:
                raise _Stop("time_budget")
        state.requests += 1  # before sending: a request that ends in an exception was sent as well
        if asked.search is not None:
            state.searches += 1
        result = self.client.post_json(body, headers)
        state.loop_seconds = round_half_up(self.clock() - self._started)
        signal = hard_stop(result)
        if signal is not None:
            note = self._hard_stop_note(signal, result)
            self._record(asked, result, signal=signal, error=note)
            raise _Stop(signal, note, failed=True)
        return result

    @staticmethod
    def _failure(result: HttpResult) -> tuple[Outcome, str] | None:
        """The outcome and the reason of a request that got no usable response; None when its body counts."""
        if result.status is None:
            return "error", result.error or "no response"
        if result.status >= 500:
            return "error", f"HTTP {result.status}"
        if result.status >= 400:
            return "invalid", f"HTTP {result.status}"
        return None

    def _failed(self, error: str) -> None:
        """Count a failed request; too many in a row end the run."""
        self._failures += 1
        self._last_failure = error
        if self._failures >= self.settings.kiwi.max_error_streak:
            note = f"{plural(self._failures, 'failed request')} in a row; last: {error}"
            raise _Stop("error_streak", note, failed=True)

    def _hard_stop_note(self, signal: HardStop, result: HttpResult) -> str:
        after = f"after {plural(self.state.requests, 'request')}"
        if signal == "http_block":
            return f"HTTP {result.status} from the source {after}"
        if signal == "redirect":
            return f"redirect to {result.location or '(no Location header)'} {after} (not followed)"
        return f"bot-check page {after}"

    def _record(
        self,
        asked: _Asked,
        result: HttpResult,
        *,
        outcome: Outcome | None = None,
        signal: HardStop | None = None,
        error: str | None = None,
        results: int = 0,
        fitting: Sequence[Offer] = (),
    ) -> None:
        self._report(
            LookupRecord(
                seq=self.state.requests,
                provider=PROVIDER_NAME,
                trip=None if asked.trip is None else asked.trip.key,
                search="" if asked.search is None else str(asked.search),
                follow_up=asked.follow_up,
                outcome=outcome,
                signal=signal,
                http_status=result.status,
                latency_ms=result.latency_ms,
                results=results,
                fitting=len(fitting),
                cheapest=min((offer.price_usd for offer in fitting), default=None),
                error=None if error is None else error[: wire.ERROR_CHARS],
            )
        )
