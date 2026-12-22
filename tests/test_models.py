"""The records of flights, bags and offers, their order, trip keys and the record of a failed run
(ARCHITECTURE.md §1, §5.3, §5.5).

An answer of the source and a stored file are held to the same rules, because the records check themselves: whatever
they accept can be stored and loaded again.
"""

from __future__ import annotations

import random
from dataclasses import FrozenInstanceError, replace
from datetime import datetime
from typing import Any, get_args

import pytest

from skywatch.models import (
    FARE_SOURCE_BY_MODE,
    Bags,
    BundleMode,
    Fare,
    FareSource,
    IngestResult,
    Offer,
    is_booking_link,
    split_trip_key,
    trip_key,
)
from tests.fixtures.core import make_flight, make_offer

FLIGHT = make_flight("JFK", "KEF", "2027-04-08T23:10", "2027-04-09T08:55", 345, ["LGW/LHR"], ["Icelandair", "easyJet"])


# ---- flights -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "fields",
    [
        {"origin": "7X9", "dest": "123"},
        {"departs": "2028-02-29T00:00", "arrives": "2028-02-29T23:59"},
        {"arrives": "2027-04-08T09:00"},  # across the date line it lands before it takes off
        {"arrives": "2027-04-07T23:30"},
        {"minutes": 1},
        {"stops": ()},
        {"stops": ("KEF", "LGW/LHR", "KEF")},
        {"airlines": ()},
    ],
    ids=str,
)
def test_a_flight_may_have(fields: dict[str, Any]) -> None:
    flight = replace(FLIGHT, **fields)
    assert {name: getattr(flight, name) for name in fields} == fields


BAD_CODES: list[Any] = ["", "JF", "JFKX", "jfk", "JF ", "JFK\n", "ÄBC", "J/K", None, 123]
BAD_TIMES: list[Any] = [
    "",
    "2027-04-08",
    "2027-04-08 23:10",
    "2027-04-08T23:10:00",
    "2027-04-08T23:10Z",
    "2027-04-08T23:10\n",
    "2027-4-8T23:10",
    "20270408T2310",
    "2027-04-08T24:00",
    "2027-04-08T23:60",
    "2027-02-29T12:00",
    "2027-13-01T12:00",
    "0000-01-01T12:00",
    None,
    datetime(2027, 4, 8, 23, 10),
]


@pytest.mark.parametrize("field", ["origin", "dest"])
@pytest.mark.parametrize("value", BAD_CODES, ids=repr)
def test_a_flight_refuses_an_airport_that_is_not_three_capitals_or_digits(field: str, value: Any) -> None:
    with pytest.raises(ValueError, match="not an airport code"):
        replace(FLIGHT, **{field: value})


@pytest.mark.parametrize("field", ["departs", "arrives"])
@pytest.mark.parametrize("value", BAD_TIMES, ids=repr)
def test_a_flight_refuses_a_time_that_does_not_exist_or_is_written_otherwise(field: str, value: Any) -> None:
    with pytest.raises(ValueError, match="not a local time"):
        replace(FLIGHT, **{field: value})


@pytest.mark.parametrize("value", [0, -345, 345.0, 345.5, "345", True, None], ids=repr)
def test_a_flight_refuses_minutes_that_are_not_a_whole_number_from_1(value: Any) -> None:
    with pytest.raises(ValueError, match="not a travel time"):
        replace(FLIGHT, minutes=value)


@pytest.mark.parametrize("value", ["", "KE", "kef", "KEF ", "KEF/", "/KEF", "LGW-LHR", "LGW/LHR/STN", None], ids=repr)
def test_a_flight_refuses_a_stop_that_is_not_one_code_or_two(value: Any) -> None:
    with pytest.raises(ValueError, match="not a stop"):
        replace(FLIGHT, stops=("KEF", value))


@pytest.mark.parametrize("value", ["", " ", "\t", None, 5], ids=repr)
def test_a_flight_refuses_a_blank_airline(value: Any) -> None:
    with pytest.raises(ValueError, match="not an airline name"):
        replace(FLIGHT, airlines=("Icelandair", value))


def test_a_flight_names_every_airline_once() -> None:
    with pytest.raises(ValueError, match="named twice"):
        replace(FLIGHT, airlines=("Icelandair", "easyJet", "Icelandair"))


# ---- bags and offers -------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [-1, 1.0, "1", True, None], ids=repr)
def test_bags_are_three_whole_numbers_from_0(value: Any) -> None:
    assert Bags(0, 0, 0) != Bags(0, 0, 2)
    for counts in ((value, 1, 0), (1, value, 0), (1, 1, value)):
        with pytest.raises(ValueError, match="not a number of bags"):
            Bags(*counts)


@pytest.mark.parametrize("value", [0, -460, 460.0, 460.5, "460", True, None], ids=repr)
def test_an_offer_refuses_a_price_that_is_not_a_whole_number_from_1(value: Any) -> None:
    assert make_offer(1).price_usd == 1
    with pytest.raises(ValueError, match="not a price"):
        make_offer(value)


@pytest.mark.parametrize(
    "link", ["https://kiwi.com/u/9jyp445c7d", "https://www.kiwi.com/deep?from=JFK&to=KEF", "https://kiwi.com/us/book#a"]
)
def test_a_page_of_kiwi_com_is_a_booking_link(link: str) -> None:
    assert is_booking_link(link)
    assert make_offer(link=link).link == link


@pytest.mark.parametrize(
    "link",
    [
        "",
        "kiwi.com/u/9jyp445c7d",
        "http://kiwi.com/u/9jyp445c7d",
        "https://kiwi.com",
        "https://kiwi.com.example.org/u/1",
        "https://kiwi.com@example.org/u/1",
        "https://notkiwi.com/u/1",
        "https://kiwi-com/u/1",
        "https://example.org/https://kiwi.com/u/1",
        "https://kiwi.com/u/1 2",
        " https://kiwi.com/u/1",
        "https://kiwi.com/u/1\n",
        "javascript:alert(1)",
        5,
    ],
    ids=repr,
)
def test_any_other_link_is_refused(link: Any) -> None:
    assert not is_booking_link(link)
    with pytest.raises(ValueError, match="not a booking link"):
        make_offer(link=link)


def test_an_offer_may_come_without_bags_and_link() -> None:
    offer = make_offer(bags=None, link=None)
    assert (offer.bags, offer.link) == (None, None)


def test_an_offer_is_not_back_before_it_left() -> None:
    assert make_offer(depart="2027-04-08", back="2027-04-08", back_times=("23:15", "23:59", 0)).days == 1
    with pytest.raises(ValueError, match="back on 2027-04-07, before leaving on 2027-04-08"):
        make_offer(depart="2027-04-08", back="2027-04-07")


@pytest.mark.parametrize(
    ("offer", "depart", "back", "days"),
    [
        (make_offer(), "2027-04-08", "2027-04-11", 4),
        (make_offer(depart="2026-12-30", back="2027-01-02"), "2026-12-30", "2027-01-02", 4),
        (make_offer(depart="2028-02-28", back="2028-03-06"), "2028-02-28", "2028-03-06", 8),  # a leap year
        # The landing counts, not the take-off: the day before it, or the day after it across the date line.
        (make_offer(back="2027-04-11", back_times=("23:55", "02:10", 1)), "2027-04-08", "2027-04-11", 4),
        (make_offer(back="2027-04-11", back_times=("00:20", "23:40", -1)), "2027-04-08", "2027-04-11", 4),
    ],
)
def test_the_dates_of_an_offer_run_from_home_to_home(offer: Offer, depart: str, back: str, days: int) -> None:
    assert (offer.depart_date, offer.return_date, offer.days) == (depart, back, days)


def test_an_offer_states_its_home_airport_and_the_direction_with_more_stops() -> None:
    assert make_offer(origin="BWI", home="DCA").origin == "BWI"
    assert make_offer().stops == 0
    assert make_offer(stops=(["LGW/LHR"], [])).stops == 1
    assert make_offer(stops=(["KEF"], ["CPH", "OSL"])).stops == 2


def test_offers_are_ordered_by_price_travel_time_take_off_and_landing_at_home() -> None:
    ordered = [
        make_offer(459, minutes=(900, 900)),
        make_offer(460, minutes=(400, 300)),
        make_offer(460, minutes=(350, 360)),  # 710 minutes in all, although the flight out is the faster one
        make_offer(460, minutes=(345, 375), depart="2027-04-07", back="2027-04-12"),
        make_offer(460, minutes=(345, 375), out_times=("09:00", "18:45", 0), back="2027-04-12"),
        make_offer(460, minutes=(345, 375), back_times=("17:45", "20:00", 0)),
        make_offer(460, minutes=(345, 375), back_times=("19:50", "22:05", 0)),
        make_offer(460, minutes=(345, 375), back="2027-04-12", back_times=("05:00", "07:15", 0)),
        make_offer(1001, minutes=(300, 300)),  # numbers, not texts: 1001 is more than 460
    ]
    for seed in range(20):
        shuffled = random.Random(seed).sample(ordered, len(ordered))
        assert sorted(shuffled, key=Offer.sort_key) == ordered


def test_a_checked_record_cannot_be_changed() -> None:
    record: Any
    for record, name in ((FLIGHT, "minutes"), (Bags(1, 0, 0), "cabin_bag"), (make_offer(), "price_usd")):
        with pytest.raises(FrozenInstanceError):
            setattr(record, name, -1)


# ---- trip keys, fares and runs -------------------------------------------------------------------


def test_a_trip_key_joins_the_city_and_the_slot() -> None:
    assert trip_key("rek", "break_8@spring-2027") == "REK:break_8@spring-2027"
    assert split_trip_key("REK:break_8@spring-2027") == ("REK", "break_8@spring-2027")
    with pytest.raises(ValueError, match="not a trip key: 'REK'"):
        split_trip_key("REK")


def test_a_fare_shows_the_price_and_the_dates_of_its_offer() -> None:
    offer = make_offer(460, depart="2027-03-05", back="2027-03-14")
    fare = Fare("REK", "break_8", "break_8@spring-2027", "spring-2027", offer, "kiwi", "2027-01-20T16:17:12Z", "x")
    assert (fare.key, fare.price_usd) == ("REK:break_8@spring-2027", 460)
    assert (fare.depart_date, fare.return_date, fare.days) == ("2027-03-05", "2027-03-14", 10)


def test_every_mode_has_a_source_of_its_own_and_only_live_fares_come_from_kiwi_com() -> None:
    assert set(FARE_SOURCE_BY_MODE) == set(get_args(BundleMode))
    assert sorted(FARE_SOURCE_BY_MODE.values()) == sorted(get_args(FareSource))
    assert FARE_SOURCE_BY_MODE["live"] == "kiwi"


def test_a_failed_run_has_no_store_no_answers_and_the_status_error() -> None:
    failed = IngestResult.failed()
    assert (failed.offers, failed.checked, failed.lookups) == (None, frozenset(), [])
    assert (failed.provider, failed.provider_status, failed.stop_reason) == ("kiwi", "error", None)
    assert (failed.requests, failed.trips_priced, failed.loop_seconds) == (0, 0, 0.0)


def test_a_name_or_a_link_that_no_file_can_hold_is_refused() -> None:
    with pytest.raises(ValueError, match="airline name"):
        replace(FLIGHT, airlines=("Air \ud83d",))  # half a character, which UTF-8 cannot encode
    assert is_booking_link("https://kiwi.com/u/abc")
    assert not is_booking_link("https://kiwi.com/u/\ud83d") and not is_booking_link("https://kiwi.com/u/é")
