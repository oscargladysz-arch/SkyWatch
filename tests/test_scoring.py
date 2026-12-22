"""Scoring math (ARCHITECTURE.md §7.1, §7.4, §7.5): sample statistics, drop, tiers, deal score, colors, preview."""

from __future__ import annotations

import random
from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

import pytest

from skywatch.colors import NO_DATA_COLOR, TIER_COLORS, WARMING_COLOR, score_color
from skywatch.scoring import (
    ALL_TIERS,
    DEAL_TIERS,
    ProvisionalInput,
    baseline_stats,
    classify_tier,
    compute_drop_pct,
    deal_score,
    distance_band,
    is_deal_tier,
    percentile_scores,
    provisional_value_scores,
    round_half_up,
)


def one_decimal(value: Fraction) -> float:
    """Half-up, away from zero on a tie, to one decimal."""
    exact = Decimal(value.numerator) / Decimal(value.denominator)
    return float(exact.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


# ---- §7.1 statistics ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("prices", "median", "p25"),
    [
        ([700], 700.0, 700.0),
        ([300, 100, 200], 200.0, 150.0),
        ([500, 520, 480, 510], 505.0, 495.0),
        ([461, 468, 452, 471, 449, 455], 458.0, 452.8),  # 452.75
        ([631, 598], 614.5, 606.3),  # 606.25
        ([100, 101, 102, 103, 104, 105], 102.5, 101.3),  # 101.25, half to even would be 101.2
    ],
)
def test_statistics_of_the_daily_lowest_prices(prices, median, p25):
    extremes = {"min": min(prices), "max": max(prices)}
    assert baseline_stats(prices) == {"median": median, "p25": p25, **extremes, "sample_days": len(prices)}


def test_no_samples_have_no_statistics():
    assert baseline_stats([]) is None


def test_median_and_quartile_interpolate_between_the_sorted_prices():
    def at(prices: Sequence[int], quarters: int) -> float:
        position = Fraction((len(prices) - 1) * quarters, 4)
        low = sorted(prices)[int(position)]
        high = sorted(prices)[min(int(position) + 1, len(prices) - 1)]
        return one_decimal(low + (position - int(position)) * (high - low))

    rng = random.Random(42)
    for _ in range(300):
        prices = [rng.randint(80, 2500) for _ in range(rng.randint(1, 40))]
        stats = baseline_stats(prices)
        assert (stats["median"], stats["p25"]) == (at(prices, 2), at(prices, 1))


# ---- §7.4 drop and tiers --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("median", "price", "drop"),
    [
        (458.0, 338, 26.2),
        (500, 400, 20.0),
        (500, 500, 0.0),
        (500, 600, -20.0),
        (780.5, 512, 34.4),
        (3, 2, 33.3),
        (2000, 1901, 5.0),  # 4.95
        (2000, 1951, 2.5),  # 2.45, half to even would be 2.4
        (2000, 2049, -2.5),  # -2.45
    ],
)
def test_the_drop_is_positive_below_the_usual_price(median, price, drop):
    assert compute_drop_pct(median, price) == drop


def test_the_drop_rounds_half_away_from_zero_for_any_price():
    rng = random.Random(7)
    for _ in range(2000):
        # Every second whole dollar against a usual price of 400 or 2,000 dollars gives an exact half.
        tenths, price = rng.choice((4000, 20000, rng.randint(1000, 30000))), rng.randint(50, 4000)
        exact = Fraction(tenths - 10 * price, tenths) * 100
        assert compute_drop_pct(tenths / 10, price) == one_decimal(exact), (tenths, price)


def test_a_price_a_little_above_the_usual_one_has_no_negative_zero():
    assert str(compute_drop_pct(2100.5, 2101)) == "0.0"  # -0.02


def test_a_drop_needs_a_positive_usual_price():
    with pytest.raises(ValueError):
        compute_drop_pct(0, 100)


@pytest.mark.parametrize(
    ("median", "price", "tier"),
    [
        (1000, 100, "STEAL"),
        (1000, 700, "STEAL"),
        (1000, 701, "GREAT_DEAL"),
        (1000, 850, "GREAT_DEAL"),
        (1000, 851, "GOOD_DEAL"),
        (1000, 950, "GOOD_DEAL"),
        (1000, 951, "TYPICAL"),
        (1000, 1000, "TYPICAL"),
        (1000, 1049, "TYPICAL"),
        (1000, 1050, "ABOVE_AVG"),
        (1000, 1199, "ABOVE_AVG"),
        (1000, 1200, "OVERPRICED"),
        (1000, 3000, "OVERPRICED"),
        # The drop is rounded first: 29.95, 14.95, 4.95, -4.95 and -19.95 count as the round number.
        (2000, 1401, "STEAL"),
        (2000, 1701, "GREAT_DEAL"),
        (2000, 1901, "GOOD_DEAL"),
        (2000, 2099, "ABOVE_AVG"),
        (2000, 2399, "OVERPRICED"),
    ],
)
def test_the_tier_follows_the_rounded_drop(median, price, tier):
    assert classify_tier(compute_drop_pct(median, price)) == tier


def test_a_drop_is_rounded_before_it_gets_its_tier():
    drops = {29.95: "STEAL", 29.94: "GREAT_DEAL", 4.95: "GOOD_DEAL", -4.95: "ABOVE_AVG", -19.94: "ABOVE_AVG"}
    assert {drop: classify_tier(drop) for drop in drops} == drops


def test_three_tiers_are_deals():
    assert ALL_TIERS == ("STEAL", "GREAT_DEAL", "GOOD_DEAL", "TYPICAL", "ABOVE_AVG", "OVERPRICED")
    assert DEAL_TIERS == ("STEAL", "GREAT_DEAL", "GOOD_DEAL")
    assert [is_deal_tier(tier) for tier in ALL_TIERS] == [True, True, True, False, False, False]
    assert not is_deal_tier(None)


# ---- §7.4 deal score and colors -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("price", "score"),
    [
        (100, 100.0),
        (600, 100.0),
        (601, 99.9),
        (700, 87.5),
        (950, 56.3),  # 56.25
        (1000, 50.0),
        (1050, 43.8),  # 43.75
        (1399, 0.1),
        (1400, 0.0),
        (5000, 0.0),
    ],
)
def test_the_deal_score_is_100_at_40_percent_below_the_usual_price_and_0_at_40_above(price, score):
    assert deal_score(compute_drop_pct(1000, price)) == score


def test_the_deal_score_with_another_clamp():
    assert [deal_score(drop, clamp_pct=20) for drop in (25.0, 20.0, 10.0, 0.0, -20.0)] == [100, 100, 75, 50, 0]
    with pytest.raises(ValueError):
        deal_score(10.0, clamp_pct=0)


@pytest.mark.parametrize(
    ("score", "color"),
    [
        (20, "#F35F41"),
        (25, "#F6713F"),
        (40, "#FBA233"),
        (43.75, "#FBAD2E"),
        (56.25, "#CFD32D"),
        (68.75, "#7FE353"),
        (70, "#78E259"),
        (82.8, "#34E07D"),
        (87.5, "#1EE37A"),
    ],
)
def test_the_color_runs_from_red_over_yellow_to_green(score, color):
    assert score_color(score) == color


def test_the_middle_of_a_tier_has_the_color_of_the_tier():
    assert score_color(-10) == score_color(0) == TIER_COLORS["OVERPRICED"] == "#EF4444"
    assert score_color(deal_score(-12.5)) == TIER_COLORS["ABOVE_AVG"] == "#FB923C"
    assert score_color(deal_score(0.0)) == TIER_COLORS["TYPICAL"] == "#FBBF24"
    assert score_color(deal_score(10.0)) == TIER_COLORS["GOOD_DEAL"] == "#A3E635"
    assert score_color(deal_score(22.5)) == TIER_COLORS["GREAT_DEAL"] == "#4ADE80"
    assert score_color(150) == score_color(100) == TIER_COLORS["STEAL"] == "#00E676"
    assert (WARMING_COLOR, NO_DATA_COLOR) == ("#22D3EE", "#475569")


def test_halves_round_away_from_zero():
    assert [round_half_up(value) for value in (4.95, -4.95, 56.25, 4.94)] == [5.0, -5.0, 56.3, 4.9]
    assert [round_half_up(value, 0) for value in (2.5, 509.5, 509.4)] == [3.0, 510.0, 509.0]


# ---- §7.5 preview score ---------------------------------------------------------------------------------------


def trip(key: str, km: float, price: int) -> ProvisionalInput:
    trip_type = key.partition(":")[2].partition("@")[0]
    return ProvisionalInput(key=key, trip_type=trip_type, price_usd=price, distance_km=km)


def previews(*trips: ProvisionalInput) -> list[float]:
    """The preview score of every trip in the order given; the color must follow the score."""
    out = provisional_value_scores(trips)
    assert all(color == score_color(score) for score, color in out.values())
    return [out[one.key][0] for one in trips]


def test_the_preview_is_the_rank_of_the_price_per_km_among_the_peers():
    # Six long weekends between 2,500 and 5,000 km. Reykjavik costs $0.0805 per km; only one costs less.
    weekends = [
        trip("REK:long_weekend", 4198.6, 338),
        trip("P1:long_weekend", 2500.0, 178),  # 0.0712
        trip("P2:long_weekend", 2500.0, 228),  # 0.0912
        trip("P3:long_weekend", 3000.0, 303),  # 0.1010
        trip("P4:long_weekend", 4000.0, 470),  # 0.1175
        trip("P5:long_weekend", 4900.0, 638),  # 0.1302
    ]
    assert previews(*weekends) == [80.0, 100.0, 60.0, 40.0, 20.0, 0.0]
    assert provisional_value_scores(weekends)["REK:long_weekend"] == (80.0, "#41DF7F")


def test_a_trip_without_peers_has_the_preview_50():
    assert provisional_value_scores([trip("REK:long_weekend", 4198.6, 500)]) == {"REK:long_weekend": (50.0, "#FBBF24")}
    assert provisional_value_scores([]) == {}


def test_equal_prices_per_km_share_their_rank():
    a, b, c = trip("A:break_8@x", 1000, 100), trip("B:break_8@x", 2000, 200), trip("C:break_8@x", 6000, 300)
    assert previews(a, b) == [50.0, 50.0]
    assert previews(a, b, c) == [25.0, 25.0, 100.0]
    # Two at $0.10 and two at $0.05: 2.5 of 3 and 0.5 of 3 places down.
    assert previews(a, b, c, trip("D:break_8@x", 8000, 400)) == [16.7, 16.7, 83.3, 83.3]


def test_a_distance_band_ranks_on_its_own_from_five_trips_on():
    band = [trip(f"C{i}:break_8@x", 6000, 300 + 60 * i) for i in range(5)]
    far = trip("FAR:break_8@x", 15000, 150)  # the lowest price per km of all
    assert previews(*band, far) == [100.0, 75.0, 50.0, 25.0, 0.0, 100.0]
    assert previews(*band[:4], far) == [75.0, 50.0, 25.0, 0.0, 100.0]


def test_a_distance_band_starts_at_its_lower_edge():
    lower = (0, 2500, 5000, 7500, 10000, 12500)
    assert [distance_band(km) for km in lower] == [0, 1, 2, 3, 4, 5]
    assert [distance_band(km) for km in (2499.9, 4999.9, 7499.9, 9999.9, 12499.9, 19000)] == [0, 1, 2, 3, 4, 5]


def test_trip_types_rank_apart_and_the_periods_of_a_type_together():
    trips = [
        trip("A:break_8@spring-2027", 6000, 300),
        trip("A:break_8@postgrad-2027", 6000, 600),
        trip("A:break_11@spring-2027", 6000, 900),
        trip("A:long_weekend", 6000, 100),
        trip("B:long_weekend", 6000, 200),
    ]
    assert previews(*trips) == [100.0, 0.0, 50.0, 100.0, 0.0]


def test_exact_halves_of_the_preview_round_up():
    # 81 trips, each dearer than the one before: 98.75, 96.25, 93.75 and 91.25 at every second place.
    out = previews(*(trip(f"C{i}:break_11@x", 3000.0, 1000 + i) for i in range(81)))
    assert out[:8] == [100.0, 98.8, 97.5, 96.3, 95.0, 93.8, 92.5, 91.3]


def test_the_price_per_km_counts_at_least_one_kilometre():
    assert trip("REK:long_weekend", 4198.6, 338).ppk == pytest.approx(0.0805, abs=5e-5)
    assert trip("X:long_weekend", 0.2, 50).ppk == 50.0


def test_ranks_of_a_group():
    assert percentile_scores([]) == []
    assert percentile_scores([0.3]) == [50]
    assert percentile_scores([2.0, 1.0, 3.0]) == [50, 100, 0]
    assert percentile_scores([1.0, 1.0, 2.0]) == [75, 75, 0]


def preview_by_counting(one: ProvisionalInput, trips: Sequence[ProvisionalInput]) -> float:
    """§7.5 written out: count the cheaper and the equal ones among the other trips of the group."""

    def band(t: ProvisionalInput) -> int:
        return sum(t.distance_km >= edge for edge in (2500, 5000, 7500, 10000, 12500))

    peers = [t for t in trips if t.trip_type == one.trip_type]
    near = [t for t in peers if band(t) == band(one)]
    others = [t for t in (near if len(near) >= 5 else peers) if t is not one]
    if not others:
        return 50.0
    rate = Fraction(one.price_usd, int(one.distance_km))
    rates = [Fraction(t.price_usd, int(t.distance_km)) for t in others]
    down = sum(other < rate for other in rates) + Fraction(sum(other == rate for other in rates), 2)
    return one_decimal(100 * (1 - down / len(others)))


def test_the_preview_agrees_with_plain_counting():
    rng = random.Random(2027)
    slots = ("long_weekend", "break_8@a", "break_8@b", "break_11@a")
    distances = (1200, 2400, 2500, 4800, 5000, 6000, 7500, 9600, 10000, 12500, 15000)
    for size in (*range(1, 13), 40, 160):
        for _ in range(10):
            trips = [
                trip(f"C{i}:{rng.choice(slots)}", rng.choice(distances), 50 * rng.randint(2, 40)) for i in range(size)
            ]
            assert previews(*trips) == [preview_by_counting(one, trips) for one in trips]


def test_the_preview_does_not_depend_on_the_name_or_the_order_of_the_trips():
    numbers = [(4800, 500), (4900, 900), (2600, 210), (3100, 400), (4100, 380), (9000, 1200)]
    trips = [trip(f"A{i}:long_weekend", km, price) for i, (km, price) in enumerate(numbers)]
    others = [trip(f"Z{9 - i}:long_weekend", km, price) for i, (km, price) in enumerate(numbers)]
    assert previews(*trips) == list(reversed(previews(*reversed(others))))
