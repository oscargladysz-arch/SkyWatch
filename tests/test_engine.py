"""The engine of one run (ARCHITECTURE.md §7, §8): the current fare, the reasons without a price, daily samples,
statuses, scores, aggregations, state files and the dispatch of alerts."""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Collection, Iterable, Mapping
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from skywatch import engine
from skywatch.config import Secrets, Settings
from skywatch.history.baselines import BaselineStore, save_baselines
from skywatch.history.offers import OfferStore, save_offers
from skywatch.history.statefile import StateModeError
from skywatch.models import BundleMode, Offer
from skywatch.paths import DATA_DIR, state_paths
from skywatch.timeutil import iso_utc
from tests.fixtures.core import NOW, RUN_DAY, make_ctx, make_offer, make_settings, make_store, make_trip, small_catalog
from tests.fixtures.engine.factory import EARLIER_AT, RUN_AT, FakeNotifier, make_ingest, make_scored, small_scenario

SETTINGS = make_settings()
CATALOG = small_catalog()
NO_SECRETS = Secrets()
HOME = ["EWR", "JFK", "PHL", "IAD", "BWI", "DCA"]
REK = "REK:long_weekend"
LIM = "LIM:break_8@spring-2027"
NCE = "NCE:break_8@spring-2027"
TYO = "TYO:break_11@spring-2027"

# The samples of earlier days: a usual price of 458 for Reykjavik and of 614.5 for Lima.
REK_SERIES = {
    "2026-12-08": 461,
    "2026-12-15": 468,
    "2026-12-22": 452,
    "2026-12-29": 471,
    "2027-01-06": 449,
    "2027-01-13": 455,
}
LIM_SERIES = {"2027-01-06": 631, "2027-01-17": 598}


def june(price: int) -> Offer:
    """Reykjavik, June 3 to 6, 2027."""
    return make_offer(price, "2027-06-03", "2027-06-06")


def lima(price: int, depart: str = "2027-03-05", back: str = "2027-03-12") -> Offer:
    return make_offer(price, depart, back, dest="LIM")


def stored(
    *attempts: tuple[str, str, Iterable[Offer] | None], now: datetime = NOW, settings: Settings = SETTINGS
) -> OfferStore:
    """The store after these attempts: (trip key, start of the run, the offers of its answer or None for no answer)."""
    ctx = make_ctx(now.date(), settings)
    return make_store(*((make_trip(key, ctx=ctx), at, offers) for key, at, offers in attempts))


def run(
    data_dir: Path,
    offers: OfferStore | None,
    checked: Collection[str] = (),
    *,
    settings: Settings = SETTINGS,
    secrets: Secrets = NO_SECRETS,
    **options: Any,
) -> engine.EngineResult:
    """One engine run on the small catalog. `offers` is the store that ingestion hands over, None when it failed, and
    `checked` names the trips that got their answer in this run."""
    options = {"now": NOW, "telemetry": None, "send_alerts": True, "persist": True, **options}
    return engine.process_run(settings, secrets, CATALOG, make_ingest(offers, checked), data_dir=data_dir, **options)


def run_with(
    data_dir: Path,
    answers: Mapping[str, Iterable[Offer]],
    *,
    now: datetime = NOW,
    settings: Settings = SETTINGS,
    **options: Any,
) -> engine.EngineResult:
    """An engine run in which each of these trips got this answer."""
    offers = stored(*((key, iso_utc(now), found) for key, found in answers.items()), now=now, settings=settings)
    return run(data_dir, offers, answers.keys(), now=now, settings=settings, **options)


def derive(
    key: str,
    *attempts: tuple[str, Iterable[Offer] | None],
    checked: Collection[str] = (),
    now: datetime = NOW,
    settings: Settings = SETTINGS,
    mode: BundleMode = "live",
) -> engine.DerivedTrip:
    """What the engine makes of one trip after these attempts: (start of the run, offers or None)."""
    ctx = make_ctx(now.date(), settings)
    store = stored(*((key, at, offers) for at, offers in attempts), now=now, settings=settings)
    return engine.derive_trip(make_trip(key, ctx=ctx), store, settings, ctx, now=now, checked=checked, mode=mode)


def write_series(data_dir: Path, series: Mapping[str, Mapping[str, int]], *, mode: BundleMode = "live") -> None:
    """The daily samples as earlier runs left them."""
    store = BaselineStore()
    catalog = small_catalog(second_city=True)
    for key, days in series.items():
        for day, price in days.items():
            store.observe(make_trip(key, catalog=catalog, ctx=make_ctx(NOW.date())), day, price)
    save_baselines(state_paths(data_dir).baselines, store, mode=mode, now=NOW - timedelta(days=3))


def stored_series(data_dir: Path) -> dict[str, dict[str, int]]:
    doc = json.loads(state_paths(data_dir).baselines.read_text(encoding="utf-8"))
    return {key: block["series"] for key, block in doc["trips"].items()}


def ledger_entries(data_dir: Path) -> list[dict[str, Any]]:
    path = state_paths(data_dir).alerts_ledger
    return json.loads(path.read_text(encoding="utf-8"))["entries"] if path.exists() else []


def files_under(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


class FakeTelemetry:
    """The three methods of TelemetryRecorder that the engine calls."""

    def __init__(self) -> None:
        self.stages: list[tuple[str, dict[str, int | bool]]] = []
        self.notes: list[str] = []

    def note(self, message: str) -> None:
        self.notes.append(message)

    def add_stage(self, stage: str, **counts: int | bool) -> None:
        self.stages.append((stage, counts))

    def interim(self) -> dict[str, Any]:
        return {"status": "HEALTHY", "reasons": [], "requests": {"total": 25}}


# ---- §7.2 the current fare ------------------------------------------------------------------------------------


def test_the_current_fare_is_the_cheapest_offer_and_the_next_four_are_the_alternatives(tmp_path):
    weekends = ("06-10", "06-13", 361), ("01-28", "01-31", 520), ("08-19", "08-22", 502), ("03-04", "03-07", 489)
    offers = [make_offer(price, f"2027-{out}", f"2027-{back}") for out, back, price in weekends]
    offers += [june(338), make_offer(495, "2027-03-11", "2027-03-14")]
    trip = run_with(tmp_path, {REK: offers}).trips[REK]
    fare = trip.fare
    assert fare.offer == june(338)
    assert (fare.city, fare.trip, fare.slot, fare.break_id) == ("REK", "long_weekend", "long_weekend", None)
    assert (fare.price_usd, fare.depart_date, fare.return_date, fare.days) == (338, "2027-06-03", "2027-06-06", 4)
    assert (fare.observed_at, trip.checked_at, trip.no_data_reason) == (RUN_AT, RUN_AT, None)
    assert (trip.has_fare, trip.price_usd, trip.series) == (True, 338, {RUN_DAY: 338})
    assert [offer.price_usd for offer in trip.alternatives] == [361, 489, 495, 502]


def test_a_fare_keeps_the_time_of_its_answer_and_is_fresh_only_in_the_run_that_got_it():
    earlier = derive(REK, (EARLIER_AT, [june(338)]))
    assert (earlier.fare.observed_at, earlier.checked_at, earlier.fresh) == (EARLIER_AT, EARLIER_AT, False)
    failed_now = derive(REK, (EARLIER_AT, [june(338)]), (RUN_AT, None))
    assert (failed_now.fare.observed_at, failed_now.checked_at, failed_now.fresh) == (EARLIER_AT, EARLIER_AT, False)
    answered = derive(REK, (EARLIER_AT, [june(338)]), (RUN_AT, [june(361)]), checked={REK})
    assert (answered.fare.price_usd, answered.fare.observed_at, answered.fresh) == (361, RUN_AT, True)
    without_fare = derive(REK, (EARLIER_AT, [june(338)]), (RUN_AT, []), checked={REK})
    assert (without_fare.fare, without_fare.fresh) == (None, False)


def test_the_google_flights_link_asks_for_the_take_off_days_and_all_airports():
    # The flight home takes off on Mar 13 and is back on Mar 14, the last day of spring break.
    offer = make_offer(1160, "2027-03-04", "2027-03-14", dest="HND", back_times=("22:55", "06:10", 1))
    fare = derive(TYO, (RUN_AT, [offer]), settings=make_settings({"search": {"market": "de"}})).fare
    assert (fare.depart_date, fare.return_date, fare.days) == ("2027-03-04", "2027-03-14", 11)
    assert fare.google_flights_link.endswith("&gl=de&curr=USD")
    tfs = re.search(r"[?&]tfs=([\w-]+)", fare.google_flights_link).group(1)
    message = base64.urlsafe_b64decode(tfs + "=" * (-len(tfs) % 4))
    assert re.findall(rb"\d{4}-\d{2}-\d{2}", message) == [b"2027-03-04", b"2027-03-13"]
    codes = [code.decode() for code in re.findall(rb"\x12\x03([A-Z]{3})", message)]
    assert codes == [*HOME, "HND", "NRT", "HND", "NRT", *HOME]


@pytest.mark.parametrize(("mode", "source"), [("live", "kiwi"), ("mock", "mock"), ("demo", "demo")])
def test_the_source_of_a_fare_follows_the_mode(mode, source):
    assert derive(REK, (RUN_AT, [june(338)]), mode=mode).fare.source == source


@pytest.mark.parametrize(
    ("ttl_hours", "just_in_time", "too_old"),
    [(168, "2027-01-13T16:17:12Z", "2027-01-13T16:17:11Z"), (24, "2027-01-19T16:17:12Z", "2027-01-19T16:17:11Z")],
)
def test_an_answer_counts_for_exactly_fare_ttl_hours(ttl_hours, just_in_time, too_old):
    settings = make_settings({"state": {"fare_ttl_hours": ttl_hours}})
    assert derive(REK, (just_in_time, [june(338)]), settings=settings).fare.price_usd == 338
    assert derive(REK, (too_old, [june(338)]), settings=settings).fare is None


def test_an_offer_counts_until_the_day_before_it_leaves():
    # The reference run is on a Wednesday; search.min_lead_days is 1.
    offers = [make_offer(300, "2027-01-21", "2027-01-24"), make_offer(520, "2027-01-28", "2027-01-31")]
    wednesday = derive(REK, (RUN_AT, offers))
    thursday = derive(REK, (RUN_AT, offers), now=NOW + timedelta(days=1))
    assert (wednesday.fare.price_usd, [offer.price_usd for offer in wednesday.alternatives]) == (300, [520])
    assert (thursday.fare.price_usd, thursday.alternatives) == (520, ())


# ---- §7.3 the reasons without a price -------------------------------------------------------------------------

FULL_TTL_AGO = "2027-01-13T16:17:12Z"  # 168 hours before the run
TOO_OLD = "2027-01-13T16:17:11Z"
LATER = "2027-01-19T08:17:00Z"
GONE = [make_offer(300, "2027-01-14", "2027-01-17"), make_offer(310, "2027-01-20", "2027-01-23")]


@pytest.mark.parametrize(
    ("attempts", "reason", "checked_at"),
    [
        pytest.param([], "not_checked", None, id="never-asked"),
        pytest.param([(EARLIER_AT, None)], "lookup_failed", None, id="never-answered"),
        pytest.param([(EARLIER_AT, [])], "no_itinerary", EARLIER_AT, id="nothing-fits"),
        pytest.param([(FULL_TTL_AGO, [])], "no_itinerary", FULL_TTL_AGO, id="nothing-fits-at-the-ttl"),
        pytest.param([(EARLIER_AT, []), (LATER, None)], "no_itinerary", EARLIER_AT, id="nothing-fits-then-failed"),
        pytest.param([(TOO_OLD, [])], "stale", TOO_OLD, id="nothing-fits-too-long-ago"),
        pytest.param([(TOO_OLD, []), (LATER, None)], "lookup_failed", TOO_OLD, id="empty-too-old-then-failed"),
        pytest.param([(TOO_OLD, [june(338)])], "stale", TOO_OLD, id="price-too-old"),
        pytest.param([(TOO_OLD, [june(338)]), (LATER, None)], "lookup_failed", TOO_OLD, id="price-too-old-then-failed"),
        pytest.param([(EARLIER_AT, GONE)], "stale", EARLIER_AT, id="all-departures-passed"),
        pytest.param([(EARLIER_AT, GONE), (LATER, None)], "lookup_failed", EARLIER_AT, id="passed-then-failed"),
    ],
)
def test_the_first_reason_that_applies_explains_a_missing_price(tmp_path, attempts, reason, checked_at):
    trip = run(tmp_path, stored(*((REK, at, offers) for at, offers in attempts))).trips[REK]
    assert (trip.status, trip.no_data_reason, trip.checked_at) == ("NO_DATA", reason, checked_at)
    assert (trip.fare, trip.price_usd, trip.has_fare, trip.fresh, trip.alternatives) == (None, None, False, False, [])
    assert (trip.provisional_value_score, trip.provisional_color) == (None, None)


def test_an_answer_found_under_other_trip_rules_is_no_answer(tmp_path):
    offers = stored((REK, RUN_AT, [june(338)]), (LIM, RUN_AT, [lima(598)]))
    settings = make_settings({"trips": {"long_weekend": {"max_travel_minutes": 380}}})
    trips = run(tmp_path, offers, {REK, LIM}, settings=settings).trips
    assert (trips[REK].fare, trips[REK].no_data_reason, trips[REK].checked_at) == (None, "not_checked", None)
    assert trips[LIM].price_usd == 598


# ---- §7.1 daily samples ---------------------------------------------------------------------------------------


def test_only_a_fresh_trip_adds_the_sample_of_the_day(tmp_path):
    offers = stored((REK, RUN_AT, [june(338)]), (LIM, EARLIER_AT, [lima(598)]), (TYO, RUN_AT, []))
    result = run(tmp_path, offers, {REK, TYO})
    assert result.trips[LIM].price_usd == 598
    assert {key: trip.series for key, trip in result.trips.items() if trip.series} == {REK: {RUN_DAY: 338}}
    assert stored_series(tmp_path) == {REK: {RUN_DAY: 338}}


def test_the_sample_is_the_lowest_price_of_the_utc_day(tmp_path):
    seven_pm_in_new_york = datetime(2027, 1, 20, 19, 0, 0, tzinfo=timezone(timedelta(hours=-5)))
    runs = [
        (NOW, 338, {RUN_DAY: 338}),
        (NOW + timedelta(hours=3), 350, {RUN_DAY: 338}),
        (datetime(2027, 1, 20, 23, 59, 59, tzinfo=UTC), 330, {RUN_DAY: 330}),
        (seven_pm_in_new_york, 345, {RUN_DAY: 330, "2027-01-21": 345}),
    ]
    for now, price, series in runs:
        assert run_with(tmp_path, {REK: [june(price)]}, now=now).trips[REK].series == series
        assert stored_series(tmp_path) == {REK: series}


def test_the_usual_price_is_the_median_of_the_earlier_days_only(tmp_path):
    write_series(tmp_path, {REK: REK_SERIES})
    first = run_with(tmp_path, {REK: [june(338)]}).trips[REK]
    assert first.baseline == {"median": 458.0, "p25": 452.8, "min": 449, "max": 471, "sample_days": 6}
    assert (first.sample_days, first.series) == (6, {**REK_SERIES, RUN_DAY: 338})
    again = run_with(tmp_path, {REK: [june(330)]}, now=NOW + timedelta(hours=6)).trips[REK]
    assert again.baseline == first.baseline
    next_day = run_with(tmp_path, {REK: [june(400)]}, now=NOW + timedelta(days=1)).trips[REK]
    assert next_day.baseline == {"median": 455.0, "p25": 450.5, "min": 330, "max": 471, "sample_days": 7}


def test_a_changed_trip_rule_starts_the_history_of_its_trips_again(tmp_path):
    write_series(tmp_path, {REK: REK_SERIES, LIM: LIM_SERIES})
    settings = make_settings({"trips": {"long_weekend": {"max_travel_minutes": 380}}})
    rek = run_with(tmp_path, {REK: [june(338)]}, settings=settings).trips[REK]
    assert (rek.series, rek.baseline, rek.sample_days, rek.status) == ({RUN_DAY: 338}, None, 0, "WARMING_UP")
    assert stored_series(tmp_path) == {REK: {RUN_DAY: 338}, LIM: LIM_SERIES}
    run_with(tmp_path, {})  # the old rule again, without an answer
    assert stored_series(tmp_path) == {LIM: LIM_SERIES}


def test_samples_before_the_window_and_trips_that_are_gone_are_dropped(tmp_path):
    settings = make_settings({"history": {"window_days": 30}})  # Dec 22 to Jan 20
    gone = "PE2:break_8@spring-2027"
    write_series(tmp_path, {REK: {"2026-12-21": 100, "2026-12-22": 452, "2027-01-13": 455}, gone: LIM_SERIES})
    rek = run(tmp_path, stored(), settings=settings).trips[REK]
    assert rek.series == {"2026-12-22": 452, "2027-01-13": 455}
    assert (rek.sample_days, rek.baseline["min"]) == (2, 452)
    assert stored_series(tmp_path) == {REK: rek.series}


# ---- §7.3 statuses, §7.4 scores -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("needed", "earlier_days", "status"),
    [(3, 0, "WARMING_UP"), (3, 2, "WARMING_UP"), (3, 3, "VERIFIED"), (2, 2, "VERIFIED"), (4, 3, "WARMING_UP")],
)
def test_a_trip_has_scores_after_min_baseline_days_earlier_days(tmp_path, needed, earlier_days, status):
    write_series(tmp_path, {REK: {f"2027-01-{10 + day}": 1000 for day in range(earlier_days)}})
    settings = make_settings({"history": {"min_baseline_days": needed}})
    trip = run_with(tmp_path, {REK: [june(700)]}, settings=settings).trips[REK]
    assert (trip.status, trip.no_data_reason, trip.sample_days) == (status, None, earlier_days)
    scores = (trip.drop_pct, trip.deal_score, trip.tier, trip.color)
    assert scores == ((30.0, 87.5, "STEAL", "#1EE37A") if status == "VERIFIED" else (None, None, None, None))


def test_a_trip_without_a_fare_shows_its_usual_price_and_no_scores(tmp_path):
    write_series(tmp_path, {TYO: {"2026-12-22": 1210, "2026-12-29": 1180, "2027-01-06": 1150}})
    trip = run(tmp_path, stored()).trips[TYO]
    assert (trip.status, trip.sample_days, trip.baseline["median"]) == ("NO_DATA", 3, 1180.0)
    assert (trip.drop_pct, trip.deal_score, trip.tier, trip.color) == (None, None, None, None)


def test_the_deal_score_follows_the_clamp_setting(tmp_path):
    write_series(tmp_path, {REK: dict.fromkeys(("2027-01-11", "2027-01-12", "2027-01-13"), 1000)})
    settings = make_settings({"scoring": {"clamp_pct": 20}})
    expected = {800: (20.0, 100.0, "GREAT_DEAL"), 900: (10.0, 75.0, "GOOD_DEAL"), 1200: (-20.0, 0.0, "OVERPRICED")}
    for price, scores in expected.items():
        trip = run_with(tmp_path, {REK: [june(price)]}, settings=settings, persist=False).trips[REK]
        assert (trip.drop_pct, trip.deal_score, trip.tier) == scores


def test_the_same_prices_give_the_same_scores_in_every_region(tmp_path):
    slot = "break_11@postgrad-2027"
    airports = {"LIM": "LIM", "FUN": "FUN", "REK": "KEF", "NCE": "NCE", "TYO": "HND"}
    series = {"2027-01-06": 800, "2027-01-13": 1000, "2027-01-17": 1100}
    write_series(tmp_path, {f"{city}:{slot}": series for city in airports})
    offers = {city: make_offer(700, "2027-05-20", "2027-06-06", dest=dest) for city, dest in airports.items()}
    answers = {f"{city}:{slot}": [offer] for city, offer in offers.items()}
    result = run_with(tmp_path, answers)
    scored = [result.trips[key] for key in answers]
    assert {CATALOG.nation(trip.iso2).region for trip in scored} == {"South America", "Oceania", "Europe", "East Asia"}
    assert {(trip.status, trip.drop_pct, trip.deal_score, trip.tier, trip.color) for trip in scored} == {
        ("VERIFIED", 30.0, 87.5, "STEAL", "#1EE37A")
    }
    assert [trip.key for trip in result.deals] == sorted(answers)


# ---- §7.5 the preview score -----------------------------------------------------------------------------------


def test_the_preview_ranks_the_price_per_km_among_the_priced_trips_of_a_type(tmp_path):
    # Lima costs more than Reykjavik but less per kilometre: 598 over 5,660 km against 500 over 4,199 km. Both are
    # trips of 8 days or more, in different breaks.
    rek_break = make_offer(500, "2027-05-17", "2027-05-24")
    answers = {LIM: [lima(598)], "REK:break_8@postgrad-2027": [rek_break], REK: [june(338)], NCE: []}
    trips = run_with(tmp_path, answers).trips
    previews = {key: (trip.provisional_value_score, trip.provisional_color) for key, trip in trips.items()}
    assert {key: preview for key, preview in previews.items() if preview != (None, None)} == {
        LIM: (100.0, "#00E676"),
        "REK:break_8@postgrad-2027": (0.0, "#EF4444"),
        REK: (50.0, "#FBBF24"),  # the only long weekend with a price has no peers
    }


# ---- §7.6 aggregations ----------------------------------------------------------------------------------------


def test_the_result_holds_every_trip_of_the_universe_in_catalog_order(tmp_path):
    result = run(tmp_path, stored())
    both = ["break_8@spring-2027", "break_11@spring-2027", "break_8@postgrad-2027", "break_11@postgrad-2027"]
    long_ones = ["break_11@spring-2027", "break_11@postgrad-2027"]
    slots = {"LIM": both, "FUN": long_ones, "REK": ["long_weekend", *both], "NCE": both, "TYO": long_ones}
    assert list(result.trips) == [f"{city}:{slot}" for city, active in slots.items() for slot in active]
    assert (result.run_day, result.ctx) == (RUN_DAY, make_ctx(NOW.date()))


def test_a_trip_carries_its_place_label_limit_and_ticket_rule(tmp_path):
    trips = run(tmp_path, stored()).trips
    nice, tuvalu = trips["NCE:break_8@postgrad-2027"], trips["FUN:break_11@spring-2027"]
    assert (nice.city, nice.iso2) == ("NCE", "MC")  # the nation it is watched for, not the one it lies in
    assert (nice.slot, nice.trip, nice.break_id) == ("break_8@postgrad-2027", "break_8", "postgrad-2027")
    assert (nice.label, nice.max_travel_minutes, nice.self_transfer) == ("After graduation, 8+ days", 600, False)
    assert (tuvalu.label, tuvalu.max_travel_minutes, tuvalu.self_transfer) == ("Spring break, 11+ days", 1440, True)
    assert (trips[REK].label, trips[REK].max_travel_minutes, trips[REK].break_id) == ("Long weekend", 360, None)


def test_the_best_trip_of_a_city_is_its_best_verified_deal():
    cheap_warming = make_scored("REK:break_8@spring-2027", 200, median=None)
    good = make_scored("REK:break_11@spring-2027", 900, median=1000.0)  # drop 10.0
    best = make_scored(REK, 338)  # drop 26.2
    assert engine.pick_city_best([cheap_warming, good, best]) is best
    tie = make_scored("REK:break_8@postgrad-2027", 338)
    assert engine.pick_city_best([best, tie]) is best
    assert engine.pick_city_best([tie, best]) is tie


def test_the_best_trip_of_a_city_without_a_verified_one_is_the_cheapest():
    a = make_scored("REK:break_8@spring-2027", 450, median=None)
    b = make_scored("REK:break_11@spring-2027", 400, median=458.0, sample_days=2)
    c = make_scored("REK:break_8@postgrad-2027", 400, median=None)
    none = make_scored(REK, None)
    assert engine.pick_city_best([none, a, b, c]) is b
    assert engine.pick_city_best([none, a, c, b]) is c
    assert engine.pick_city_best([none]) is None and engine.pick_city_best([]) is None


def test_the_cheapest_trip_and_the_best_deal():
    a = make_scored(NCE, 700, median=800.0)  # drop 12.5
    b = make_scored("NCE:break_11@spring-2027", 650, median=None)
    c = make_scored("NCE:break_8@postgrad-2027", 650, median=1000.0)  # drop 35.0
    d = make_scored("NCE:break_11@postgrad-2027", 650, median=1000.0)
    none = make_scored(TYO, None)
    assert engine.pick_cheapest([none, a, b, c, d]) is b
    assert engine.pick_best_deal([none, a, b, c, d]) is c
    assert engine.pick_best_deal([none, a, b, d, c]) is d
    assert engine.pick_cheapest([]) is None and engine.pick_best_deal([]) is None
    assert engine.pick_cheapest([none]) is None and engine.pick_best_deal([b, none]) is None
    overpriced = make_scored(NCE, 2000, median=1000.0)
    assert overpriced.deal_score == 0.0 and engine.pick_best_deal([b, overpriced]) is overpriced


def test_the_cheapest_trip_of_every_type():
    lw = make_scored(REK, 338)
    dearer = make_scored("REK:break_8@spring-2027", 700, median=None)
    cheaper = make_scored(LIM, 598, median=None)
    none = make_scored(TYO, None)
    picks = engine.pick_by_trip([lw, dearer, cheaper, none])
    assert list(picks.items()) == [("long_weekend", lw), ("break_8", cheaper), ("break_11", None)]
    assert engine.pick_by_trip([]) == {"long_weekend": None, "break_8": None, "break_11": None}


def test_a_nation_is_as_far_as_its_best_trip():
    verified, warming, no_data = make_scored(REK), make_scored(LIM, 598, median=None), make_scored(REK, None)
    for trips, status, coverage in (
        ([warming, verified, no_data], "VERIFIED", "LIVE"),
        ([no_data, warming], "WARMING_UP", "WARMING_UP"),
        ([no_data], "NO_DATA", "NO_DATA"),
        ([], "NO_DATA", "NO_DATA"),
    ):
        assert (engine.best_status(trips), engine.nation_coverage(trips)) == (status, coverage)


def test_coverage_counts_nations_cities_and_trips(tmp_path):
    trips = {key: trip for key, trip in run(tmp_path, stored()).trips.items() if trip.city != "TYO"}
    trips[REK] = make_scored(REK)
    trips[LIM] = make_scored(LIM, 598, median=None)
    trips[NCE] = make_scored(NCE, 731, median=728.0, fresh=False)
    coverage = engine.compute_coverage(small_catalog(second_city=True), trips)
    assert coverage == {
        "nations_total": 5,
        "live": 2,  # Iceland, Monaco
        "warming_up": 1,  # Peru
        "no_data": 2,  # Tuvalu, and Japan without any trip
        "gateway_mapped": 1,  # Monaco
        "cities_total": 6,
        "trips_total": 15,
        "trips_with_fares": 3,
        "trips_verified": 2,
        "trips_warming": 1,
    }
    assert engine.baseline_maturity_pct(coverage) == 66.7
    assert [nation.iso2 for nation in CATALOG.nations if engine.is_gateway_nation(nation)] == ["MC"]


@pytest.mark.parametrize(
    ("with_fares", "verified", "pct"),
    [(0, 0, 0.0), (16, 1, 6.3), (8, 1, 12.5), (3, 1, 33.3), (3, 2, 66.7), (4, 4, 100.0)],
)
def test_baseline_maturity_rounds_half_up(with_fares, verified, pct):
    assert engine.baseline_maturity_pct({"trips_with_fares": with_fares, "trips_verified": verified}) == pct


def test_a_run_reports_its_coverage_and_stage_counts(tmp_path):
    may = "LIM:break_8@postgrad-2027"
    write_series(tmp_path, {REK: REK_SERIES, LIM: LIM_SERIES, may: REK_SERIES})
    earlier = [(LIM, EARLIER_AT, [lima(598)]), (may, EARLIER_AT, [lima(450, "2027-05-20", "2027-05-27")])]
    offers = stored((REK, RUN_AT, [june(338)]), (TYO, RUN_AT, []), *earlier)
    telemetry, notifier = FakeTelemetry(), FakeNotifier({"telegram": "error"})
    result = run(tmp_path, offers, {REK, TYO}, telemetry=telemetry, notifier=notifier)
    counted = ("live", "warming_up", "no_data", "trips_with_fares", "trips_verified")
    assert [result.coverage[name] for name in counted] == [2, 0, 3, 3, 2]
    assert result.baseline_maturity_pct == 66.7
    assert telemetry.stages == [
        ("engine", {"trips": 17, "with_fare": 3, "verified": 2, "fresh": 1}),
        ("alerts", {"candidates": 1, "new": 1, "sent": 0}),
    ]


# ---- §6.2 state files -----------------------------------------------------------------------------------------


def test_a_run_that_does_not_persist_writes_nothing(tmp_path):
    answers = {REK: [june(338)]}
    run_with(tmp_path / "new", answers, persist=False)
    assert not (tmp_path / "new").exists()
    write_series(tmp_path, {REK: REK_SERIES})
    before = files_under(tmp_path)
    result = run_with(tmp_path, answers, persist=False, notifier=FakeNotifier())
    assert (result.trips[REK].series[RUN_DAY], result.alerts_sent) == (338, 1)
    assert files_under(tmp_path) == before


def test_the_engine_writes_the_samples_and_the_ledger_but_not_the_offers(tmp_path):
    deal_run(tmp_path, notifier=FakeNotifier())
    paths = state_paths(tmp_path)
    assert {tmp_path / name for name in files_under(tmp_path)} == {paths.baselines, paths.alerts_ledger}


def test_after_a_failed_ingestion_the_stored_offers_still_give_the_fares(tmp_path):
    nothing_stored = run(tmp_path, None, mode="mock")
    assert {trip.no_data_reason for trip in nothing_stored.trips.values()} == {"not_checked"}
    other_rules = make_settings({"trips": {"break_8": {"max_travel_minutes": 500}}})
    offers = stored((LIM, EARLIER_AT, [lima(598)]), settings=other_rules)
    ctx = make_ctx(NOW.date())
    offers.put_answer(make_trip(REK, ctx=ctx), [june(338)], EARLIER_AT)
    offers.put_failure(make_trip(TYO, ctx=ctx), EARLIER_AT)
    path = state_paths(tmp_path).offers
    save_offers(path, offers, mode="mock", now=NOW - timedelta(days=3))
    before = path.read_bytes()
    result = run(tmp_path, None, mode="mock")
    assert (result.trips[REK].price_usd, result.trips[REK].fresh) == (338, False)
    assert (result.trips[LIM].fare, result.trips[LIM].no_data_reason) == (None, "not_checked")
    assert result.trips[TYO].no_data_reason == "lookup_failed"
    assert path.read_bytes() == before


def test_state_of_another_mode_is_refused(tmp_path):
    write_series(tmp_path, {LIM: LIM_SERIES}, mode="mock")
    with pytest.raises(StateModeError):
        run(tmp_path, stored())


def test_a_mock_or_demo_run_refuses_the_live_data_dir():
    before = files_under(DATA_DIR) if DATA_DIR.exists() else {}
    for mode, persist in (("mock", True), ("demo", False)):
        with pytest.raises(StateModeError):
            run_with(DATA_DIR, {REK: [june(338)]}, mode=mode, persist=persist)
    assert (files_under(DATA_DIR) if DATA_DIR.exists() else {}) == before


# ---- §8 alerts ------------------------------------------------------------------------------------------------


def deal_run(data_dir: Path, price: int = 338, **options: Any) -> engine.EngineResult:
    """A run that finds Reykjavik at `price` against a usual price of 458."""
    if not state_paths(data_dir).baselines.exists():
        write_series(data_dir, {REK: REK_SERIES}, mode=options.get("mode", "live"))
    return run_with(data_dir, {REK: [june(price)]}, **options)


@pytest.mark.parametrize("mode", ["live", "mock"])
def test_a_new_deal_is_dispatched_with_the_context_of_the_run(tmp_path, mode):
    notifier, telemetry = FakeNotifier(), FakeTelemetry()
    settings = make_settings({"dashboard": {"url": "https://me.github.io/SkyWatch/"}})
    result = deal_run(tmp_path, notifier=notifier, telemetry=telemetry, settings=settings, mode=mode)
    trip = result.trips[REK]
    assert (trip.drop_pct, trip.deal_score, trip.tier, trip.color) == (26.2, 82.8, "GREAT_DEAL", "#34E07D")
    assert result.deals == result.new_deals == [trip]
    ((deals, context),) = notifier.calls
    assert deals == [trip]
    assert context == {
        "now": NOW,
        "run_day": RUN_DAY,
        "mode": mode,
        "dashboard_url": "https://me.github.io/SkyWatch/",
        "health": {"status": "HEALTHY", "reasons": [], "requests": {"total": 25}},
        "coverage": result.coverage,
        "baseline_maturity_pct": 100.0,
        "candidates_total": 1,
    }
    assert (result.alerts_sent, result.alert_channels) == (1, {"telegram": "sent", "email": "not_configured"})
    ((entry),) = ledger_entries(tmp_path)
    assert (entry["trip"], entry["price_usd"], entry["sent_at"]) == (REK, 338, RUN_AT)


def test_only_a_trip_answered_in_this_run_can_alert(tmp_path):
    write_series(tmp_path, {REK: REK_SERIES})
    notifier = FakeNotifier()
    result = run(tmp_path, stored((REK, EARLIER_AT, [june(338)])), notifier=notifier)
    trip = result.trips[REK]
    assert (trip.status, trip.fresh, trip.drop_pct, trip.tier) == ("VERIFIED", False, 26.2, "GREAT_DEAL")
    assert (result.deals, notifier.calls) == ([], [])


def test_all_new_deals_go_out_together_the_biggest_drop_first(tmp_path):
    at_800 = dict.fromkeys(("2027-01-11", "2027-01-12", "2027-01-13"), 800)
    write_series(tmp_path, {REK: REK_SERIES, LIM: at_800, NCE: at_800})
    notifier = FakeNotifier({"telegram": "sent", "email": "sent"})
    answers = {REK: [june(338)], LIM: [lima(500)]}
    result = run_with(tmp_path, answers, notifier=notifier)
    assert (notifier.sent_keys, result.alerts_sent) == ([[LIM, REK]], 2)  # 37.5% and 26.2%
    both = ["email", "telegram"]
    assert {entry["trip"]: entry["channels"] for entry in ledger_entries(tmp_path)} == {LIM: both, REK: both}
    answers[NCE] = [make_offer(600, "2027-03-05", "2027-03-12", dest="NCE")]
    telemetry = FakeTelemetry()
    later = run_with(tmp_path, answers, now=NOW + timedelta(hours=8), notifier=notifier, telemetry=telemetry)
    assert (notifier.sent_keys[1:], notifier.calls[1][1]["candidates_total"]) == ([[NCE]], 3)
    assert ([trip.key for trip in later.deals], later.alerts_sent) == ([LIM, REK, NCE], 1)
    assert telemetry.stages[-1] == ("alerts", {"candidates": 3, "new": 1, "sent": 1})
    assert telemetry.notes == []


def test_a_sent_deal_alerts_again_only_when_it_gets_five_percent_cheaper(tmp_path):
    notifier = FakeNotifier()
    sent = {}
    for hours, price in ((0, 338), (24, 322), (30, 321), (36, 310), (40, 304)):
        result = deal_run(tmp_path, price, now=NOW + timedelta(hours=hours), notifier=notifier)
        assert [trip.key for trip in result.deals] == [REK]
        sent[price] = result.alerts_sent
    assert sent == {338: 1, 322: 0, 321: 1, 310: 0, 304: 1}
    assert [entry["price_usd"] for entry in ledger_entries(tmp_path)] == [338, 321, 304]
    assert len(notifier.calls) == 3


def test_a_deal_that_no_channel_sent_is_not_in_the_ledger_and_the_run_says_so(tmp_path):
    telemetry = FakeTelemetry()
    notifier = FakeNotifier({"telegram": "error", "email": "not_configured"})
    result = deal_run(tmp_path, notifier=notifier, telemetry=telemetry)
    assert (result.alerts_sent, result.alert_channels) == (0, {"telegram": "error", "email": "not_configured"})
    assert [trip.key for trip in result.new_deals] == [REK]
    assert not state_paths(tmp_path).alerts_ledger.exists()
    assert telemetry.notes == ["telegram: 1 alert could not be sent (the log says why)"]


def test_a_channel_that_fails_beside_one_that_sends_leaves_a_note_with_the_number_of_new_deals(tmp_path):
    write_series(tmp_path, {REK: REK_SERIES, LIM: dict.fromkeys(("2027-01-11", "2027-01-12", "2027-01-13"), 800)})
    answers = {REK: [june(338)]}
    run_with(tmp_path, answers, notifier=FakeNotifier({"telegram": "sent", "email": "sent"}))
    answers[LIM] = [lima(500)]
    telemetry = FakeTelemetry()
    notifier = FakeNotifier({"telegram": "sent", "email": "error"})
    result = run_with(tmp_path, answers, now=NOW + timedelta(hours=8), notifier=notifier, telemetry=telemetry)
    assert ([trip.key for trip in result.deals], result.alerts_sent) == ([LIM, REK], 1)
    channels = {entry["trip"]: entry["channels"] for entry in ledger_entries(tmp_path)}
    assert channels == {REK: ["email", "telegram"], LIM: ["telegram"]}
    assert telemetry.notes == ["email: 1 alert could not be sent (the log says why)"]


def test_a_notifier_that_raises_makes_every_channel_an_error(tmp_path):
    result = deal_run(tmp_path, notifier=FakeNotifier(raises=True))
    assert (result.alerts_sent, result.alert_channels) == (0, {"telegram": "error", "email": "error"})
    assert not state_paths(tmp_path).alerts_ledger.exists()
    assert stored_series(tmp_path)[REK][RUN_DAY] == 338  # the run goes on


def test_an_unknown_channel_status_is_an_error_and_a_missing_one_skipped(tmp_path):
    result = deal_run(tmp_path, notifier=FakeNotifier({"telegram": "delivered!"}))  # type: ignore[dict-item]
    assert (result.alerts_sent, result.alert_channels) == (0, {"telegram": "error", "email": "skipped"})


@pytest.mark.parametrize("price", [338, 450], ids=["a-deal", "no-deal"])
@pytest.mark.parametrize(
    ("overrides", "send_alerts"), [({"alerts": {"enabled": False}}, True), ({}, False)], ids=["settings", "run"]
)
def test_alerts_that_are_off_send_nothing(tmp_path, overrides, send_alerts, price):
    notifier = FakeNotifier()
    result = deal_run(tmp_path, price, notifier=notifier, settings=make_settings(overrides), send_alerts=send_alerts)
    assert [trip.key for trip in result.deals] == ([REK] if price == 338 else [])
    assert (result.alerts_sent, result.alert_channels) == (0, {"telegram": "disabled", "email": "disabled"})
    assert notifier.calls == [] and ledger_entries(tmp_path) == []


def test_without_a_new_deal_the_channels_are_idle(tmp_path):
    telegram = Secrets(telegram_bot_token="t", telegram_chat_id="c")
    email = Secrets(resend_api_key="k", alert_email_to="me@example.com")
    assert engine.idle_channel_statuses(Secrets()) == {"telegram": "not_configured", "email": "not_configured"}
    assert engine.idle_channel_statuses(telegram) == {"telegram": "skipped", "email": "not_configured"}
    notifier = FakeNotifier()
    result = deal_run(tmp_path, 450, notifier=notifier, secrets=email)
    assert (result.alert_channels, notifier.calls) == ({"telegram": "not_configured", "email": "skipped"}, [])


def test_a_run_builds_its_notifier_from_the_settings_the_secrets_and_the_catalog(tmp_path, monkeypatch):
    notifier, built = FakeNotifier(), []
    monkeypatch.setattr("skywatch.alerts.build_notifier", lambda *args: built.append(args) or notifier)
    secrets = Secrets(telegram_bot_token="t", telegram_chat_id="c")
    assert deal_run(tmp_path, secrets=secrets).alerts_sent == 1
    assert (built, notifier.sent_keys) == ([(SETTINGS, secrets, CATALOG)], [[REK]])


def test_a_broken_recorder_does_not_stop_the_alerts(tmp_path, monkeypatch):
    monkeypatch.setattr(FakeTelemetry, "interim", lambda self: 1 / 0)
    notifier = FakeNotifier()
    result = deal_run(tmp_path, notifier=notifier, telemetry=FakeTelemetry())
    assert notifier.calls[0][1]["health"] is None and result.alerts_sent == 1


# ---- the scenario of the shared fixtures ----------------------------------------------------------------------


def test_eight_runs_in_a_row(tmp_path):
    notifier = FakeNotifier()
    result = small_scenario(tmp_path, notifier=notifier)
    trips = result.trips
    assert {key: (t.status, t.fresh, t.price_usd, t.sample_days) for key, t in trips.items() if t.has_fare} == {
        LIM: ("WARMING_UP", False, 598, 2),
        REK: ("VERIFIED", True, 338, 6),
        NCE: ("VERIFIED", True, 731, 3),
        TYO: ("VERIFIED", False, 1160, 4),
    }
    reasons = {key: trip.no_data_reason for key, trip in trips.items() if not trip.has_fare}
    assert {key: reason for key, reason in reasons.items() if reason != "not_checked"} == {
        "FUN:break_11@spring-2027": "lookup_failed",
        "FUN:break_11@postgrad-2027": "lookup_failed",
        "REK:break_11@spring-2027": "no_itinerary",
        "REK:break_8@postgrad-2027": "stale",
    }
    assert trips[LIM].baseline == {"median": 614.5, "p25": 606.3, "min": 598, "max": 631, "sample_days": 2}
    assert (trips[LIM].drop_pct, trips[LIM].deal_score, trips[LIM].tier) == (None, None, None)
    assert (trips[NCE].drop_pct, trips[NCE].deal_score, trips[NCE].tier) == (-0.4, 49.5, "TYPICAL")
    assert (trips[TYO].drop_pct, trips[TYO].deal_score, trips[TYO].tier) == (0.9, 51.1, "TYPICAL")
    previews = {key: trip.provisional_value_score for key, trip in trips.items() if trip.has_fare}
    assert previews == {LIM: 100.0, REK: 50.0, NCE: 0.0, TYO: 50.0}
    assert stored_series(tmp_path)[REK] == {**REK_SERIES, RUN_DAY: 338}
    assert (notifier.sent_keys, result.alerts_sent) == ([[REK]], 1)
