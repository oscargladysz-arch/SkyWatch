"""What one run asks for: which trips, in which order, and with which searches (ARCHITECTURE.md §5.4). Pure: no I/O.

The source lists at most 15 round trips per search, and of a wide search it leaves out cheap ones that a narrower
search shows. So every trip gets a few narrow searches, and their results count together. When nothing fits, the
answers decide which searches follow.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from ..history.offers import current_offers
from ..scoring import classify_tier, compute_drop_pct, is_deal_tier
from ..trips import first_hour, misfit, slot_options

if TYPE_CHECKING:
    from ..config import Settings
    from ..history.baselines import BaselineStore
    from ..history.offers import OfferStore
    from ..models import Offer
    from ..trips import Trip, TripContext
    from .wire import SearchAnswer

WEEKEND_PARTS = 4  # the searches for the long weekends of a city, each over a part of the year
MAX_ROUNDS = 4  # of searches for a trip: the planned ones, then at most three rounds of follow-ups


@dataclass(frozen=True, slots=True)
class SearchWindow:
    """What one search asks for, besides the airports. It may let through offers that do not fit the trip: the source
    counts the return date at take-off, nights at the destination and travel time in whole hours. misfit decides."""

    depart_from: date
    depart_to: date
    return_from: date | None  # take-off of the flight home; None for the long weekend
    return_to: date | None
    nights_min: int  # nights at the destination
    nights_max: int
    depart_weekday: int | None = None  # date.weekday(); None for a break
    return_weekday: int | None = None
    depart_hour_from: int = 0  # the flight out takes off at this local hour or later
    return_hour_to: int | None = None  # the flight home takes off at this local hour or earlier
    max_hours: int | None = None  # of each direction, layovers included
    price_from: int | None = None  # the lowest price, for a further page of a full list


@dataclass(frozen=True, slots=True)
class Search:
    """One search for one trip."""

    origins: tuple[str, ...]  # the home airports asked for
    window: SearchWindow

    def __str__(self) -> str:
        """What it asks for, for the log: 'EWR,JFK out 2027-05-17..2027-07-06, 10-18 nights'."""
        w = self.window
        out = f"{','.join(self.origins)} out {_span(w.depart_from, w.depart_to)}"
        if w.depart_hour_from:
            out += f" from {w.depart_hour_from}:00"
        parts = [out]
        if w.return_from is not None and w.return_to is not None:
            back = f"back {_span(w.return_from, w.return_to)}"
            parts.append(back if w.return_hour_to is None else f"{back} until {w.return_hour_to}:59")
        parts.append(f"{w.nights_min}-{w.nights_max} nights")
        if w.max_hours is not None:
            parts.append(f"at most {w.max_hours} h")
        if w.price_from is not None:
            parts.append(f"from ${w.price_from}")
        return ", ".join(parts)


type Answered = tuple[Search, SearchAnswer]  # a search with its answer


def _span(first: date, last: date) -> str:
    return first.isoformat() if first == last else f"{first.isoformat()}..{last.isoformat()}"


# ---- which trips -----------------------------------------------------------------------------------


def current_deals(
    universe: Sequence[Trip],
    store: OfferStore,
    baselines: BaselineStore,
    settings: Settings,
    ctx: TripContext,
    *,
    now: datetime,
    today: str,
) -> list[Trip]:
    """The trips whose stored price is a deal against their own history: the biggest drops first, at most
    kiwi.recheck_deals. Every run checks them again, so that a deal on the dashboard is never old."""
    drops: list[tuple[float, int, Trip]] = []
    for index, trip in enumerate(universe):
        offers = current_offers(store.record(trip), ctx=ctx, now=now, ttl_hours=settings.state.fare_ttl_hours)
        stats = baselines.stats(trip, today)
        if not offers or stats is None or stats["sample_days"] < settings.history.min_baseline_days:
            continue
        drop = compute_drop_pct(stats["median"], offers[0].price_usd)
        if is_deal_tier(classify_tier(drop)):
            drops.append((-drop, index, trip))
    return [trip for _, _, trip in sorted(drops, key=lambda item: item[:2])[: settings.kiwi.recheck_deals]]


def plan_trips(universe: Sequence[Trip], store: OfferStore, deals: Sequence[Trip]) -> list[Trip]:
    """Every trip once: those that were never asked for, then the deals, then the others from the oldest attempt on.

    An attempt that fails counts as an attempt, so a trip that always fails waits its turn like any other.
    """
    tried = {trip.key: record.tried_at for trip in universe if (record := store.record(trip)) is not None}
    new = sorted((trip for trip in universe if trip.key not in tried), key=lambda trip: trip.coverage_key)
    first = [trip for trip in deals if trip.key in tried]
    ahead = {trip.key for trip in first}
    rest = sorted(
        (trip for trip in universe if trip.key in tried and trip.key not in ahead),
        key=lambda trip: (tried[trip.key], trip.coverage_key),
    )
    return [*new, *first, *rest]


# ---- which searches --------------------------------------------------------------------------------


def planned_searches(trip: Trip, ctx: TripContext) -> list[Search]:
    """The searches of a trip, from all home airports; ValueError for a slot without an option today.

    A long weekend is searched in parts of the year, a break with one possible day of the return by the day of the
    flight home, and long trips without a limit on the travel time in two parts by the nights at the destination.
    """
    origins = tuple(code for area in ctx.home_areas for code in area)
    whole = whole_window(trip, ctx)
    options = slot_options(trip.slot, ctx)
    if trip.trip_type == "long_weekend":
        departs = sorted({depart for depart, _ in options})
        windows = [replace(whole, depart_from=part[0], depart_to=part[-1]) for part in _split(departs, WEEKEND_PARTS)]
    elif len({ret for _, ret in options}) == 1:
        windows = _windows_by_return(trip, whole)
    elif trip.max_travel_minutes is None:
        windows = _windows_by_nights(trip, whole, ctx)
    else:
        windows = [whole]
    return [Search(origins, window) for window in windows]


def follow_ups(trip: Trip, answers: Sequence[Answered], ctx: TripContext) -> list[Search]:
    """The next round of searches for a trip after the answers of the last one; none when something fits.

    Where flights home came back into another home area, one search per home area that turned up takes the place of
    the two kinds that follow here; it covers every day of the trip. Where flights were too slow, the same search
    follows with the limit of the flight out, so that slower flights do not fill the list. A full list goes on with
    its next page, because hidden-city tickets, slow flights or trips on other days can fill it before the first one
    that fits. Where a break has one possible day of the return and no limit on the travel time, one more search
    follows for flights home that take off two days before that day; it is asked again by home area for that day only.
    """
    hours = None if trip.max_travel_minutes is None else math.ceil(trip.max_travel_minutes / 60)
    whole = whole_window(trip, ctx)
    day_before = two_days = None
    if hours is None and whole.return_from is not None:
        day_before = _flight_home_on(whole, whole.return_from)  # planned only for a break with one day of the return
        two_days = _flight_home_on(whole, whole.return_from - timedelta(days=1))
    areas: set[int] = set()
    searches: list[Search] = []
    for search, answer in answers:
        reasons = [misfit(trip, offer, ctx) for offer in answer.offers]
        if None in reasons:
            return []
        window = search.window
        if window.price_from is None:  # a first page
            found = set() if search.origins in ctx.home_areas else _areas_that_turned_up(answer.offers, reasons, ctx)
            if found and window == two_days:  # outside the days of `whole`, so it is asked again by home area
                searches += [replace(search, origins=ctx.home_areas[index]) for index in sorted(found)]
                continue
            areas |= found
            if "time" in reasons and window.max_hours != hours:
                searches.append(replace(search, window=replace(window, max_hours=hours)))
        if answer.next_price is not None:
            searches.append(replace(search, window=replace(window, price_from=answer.next_price)))
    if areas:
        searches = [Search(ctx.home_areas[index], whole) for index in sorted(areas)]
    if two_days is not None:
        searches += [replace(search, window=two_days) for search, _ in answers if search.window == day_before]
    return searches


def _areas_that_turned_up(offers: Sequence[Offer], reasons: Sequence[str | None], ctx: TripContext) -> set[int]:
    """The home areas at both ends of the round trips whose airports do not fit."""
    ends: set[str] = set()
    for offer, reason in zip(offers, reasons):
        if reason == "airport":
            ends |= {offer.outbound.origin, offer.inbound.dest}
    return {index for index, area in enumerate(ctx.home_areas) if ends & set(area)}


def whole_window(trip: Trip, ctx: TripContext) -> SearchWindow:
    """One window around the offers that can fit today; ValueError for a slot without an option.

    Outside it are, for trips without a limit on the travel time, a few with very long flights: those that take more
    than three nights off the trip, and flights home that land two days after their take-off on the first possible
    day of the return.
    """
    options = slot_options(trip.slot, ctx)
    if not options:
        raise ValueError(f"slot {trip.slot.id} has no option today")
    departs = [depart for depart, _ in options]
    limit = trip.return_max_travel_minutes
    window = SearchWindow(
        depart_from=min(departs),
        depart_to=max(departs),
        return_from=None,
        return_to=None,
        nights_min=1,
        nights_max=1,
        depart_hour_from=min(first_hour(trip.slot, depart, ctx) for depart in set(departs)),
        max_hours=None if limit is None else math.ceil(limit / 60),
    )
    if trip.trip_type == "long_weekend":
        lw = ctx.rules.long_weekend
        return replace(
            window,
            nights_min=max(0, lw.nights - 1),  # a flight out can take a night
            nights_max=lw.nights,
            depart_weekday=lw.depart_weekday,
            return_weekday=(lw.depart_weekday + lw.nights) % 7,
        )
    returns = {ret for _, ret in options}
    low, high = _nights(trip, ctx)
    return replace(
        window,
        return_from=min(returns) - timedelta(days=1),  # a flight home can land the day after its take-off
        return_to=max(returns),
        nights_min=1 if len(returns) == 1 else low,
        nights_max=high,
    )


def _nights(trip: Trip, ctx: TripContext) -> tuple[int, int]:
    """The fewest and the most nights at the destination a trip in this break can have.

    A trip of N days from home to home has N - 1 nights, less those spent in the air and the days lost by landing
    later. Each flight can take one night, and without a limit on the travel time a trip can lose one more.
    """
    days = [(ret - depart).days + 1 for depart, ret in slot_options(trip.slot, ctx)]
    lost = 2 if trip.max_travel_minutes is not None else 3
    return max(1, min(days) - 1 - lost), max(days) - 1


def _windows_by_nights(trip: Trip, whole: SearchWindow, ctx: TripContext) -> list[SearchWindow]:
    """The shortest trips apart from the others: a search over all lengths leaves out many of the cheap short ones.

    The first window ends one night below the shortest trip whose flights take no night, so it holds the trips that
    need a night or a day in the air to be long enough.
    """
    split = min((ret - depart).days for depart, ret in slot_options(trip.slot, ctx))
    parts = ((whole.nights_min, split - 1), (split, whole.nights_max))
    return [replace(whole, nights_min=low, nights_max=high) for low, high in parts if low <= high]


def _windows_by_return(trip: Trip, whole: SearchWindow) -> list[SearchWindow]:
    """For a break with one possible day of the return: the flights that take off on that day early enough to land
    on it, and the flights that take off the day before."""
    last, day_before = whole.return_to, whole.return_from
    assert last is not None and day_before is not None
    windows = []
    hour = latest_take_off(trip, last)
    if hour is not None:
        windows.append(replace(_flight_home_on(whole, last), return_hour_to=None if hour == 23 else hour))
    windows.append(_flight_home_on(whole, day_before))
    return windows


def _flight_home_on(window: SearchWindow, day: date) -> SearchWindow:
    """The window with this day only for the take-off of the flight home."""
    return replace(window, return_from=day, return_to=day)


def latest_take_off(trip: Trip, day: date) -> int | None:
    """The last local hour of ``day`` at which the fastest flight home can take off and still land on that day at home;
    None when none can."""
    last_minute = max(datetime.combine(day, time(23, 59), ZoneInfo(zone)) for zone in trip.home_zones)
    take_off = last_minute.astimezone(UTC) - timedelta(minutes=trip.min_travel_minutes)
    if trip.tz is not None:
        take_off = take_off.astimezone(ZoneInfo(trip.tz))
    if take_off.date() > day:
        return 23
    return take_off.hour if take_off.date() == day else None


def _split(days: Sequence[date], parts: int) -> list[list[date]]:
    """The days in at most ``parts`` consecutive groups whose sizes differ by at most one."""
    parts = min(parts, len(days))
    size, extra = divmod(len(days), parts)
    groups, start = [], 0
    for index in range(parts):
        end = start + size + (index < extra)
        groups.append(list(days[start:end]))
        start = end
    return groups
