"""Scoring math (ARCHITECTURE.md §7.1, §7.4, §7.5): stats, drop, tiers, deal score, gradient, provisional."""

from __future__ import annotations

import random
import statistics

import pytest

from skywatch.colors import TIER_COLORS, score_color
from skywatch.scoring import (
    ProvisionalInput,
    baseline_stats,
    classify_tier,
    compute_drop_pct,
    deal_score,
    distance_band,
    percentile_scores,
    provisional_value_scores,
    round_half_up,
    spread_score,
)

# --------------------------------------------------------------------------- §7.1 stats


def test_baseline_stats_even_series():
    stats = baseline_stats([500, 520, 480, 510])
    # sorted 480 500 510 520: median 505; inclusive p25 = (480*1 + 500*3) / 4 = 495
    assert stats == {"median": 505.0, "p25": 495.0, "min": 480, "max": 520, "sample_days": 4}


def test_baseline_stats_odd_series():
    assert baseline_stats([300, 100, 200]) == {"median": 200.0, "p25": 150.0, "min": 100, "max": 300, "sample_days": 3}


def test_baseline_stats_single_value_uses_value_for_p25():
    assert baseline_stats([700]) == {"median": 700.0, "p25": 700.0, "min": 700, "max": 700, "sample_days": 1}


def test_baseline_stats_empty_is_none():
    assert baseline_stats([]) is None


def test_baseline_stats_rounds_half_up_to_one_decimal():
    # p25 = (101*3 + 102*1)/4 = 101.25 -> 101.3 (half-up; banker's rounding would give 101.2)
    stats = baseline_stats([100, 101, 102, 103, 104, 105])
    assert stats["median"] == 102.5
    assert stats["p25"] == 101.3
    assert baseline_stats([1, 2, 3, 4])["p25"] == 1.8  # 1.75


def test_baseline_stats_match_statistics_module():
    rng = random.Random(42)
    for _ in range(200):
        values = [rng.randint(80, 2500) for _ in range(rng.randint(2, 40))]
        stats = baseline_stats(values)
        assert stats["median"] == round_half_up(statistics.median(values), 1)
        assert stats["p25"] == round_half_up(statistics.quantiles(values, n=4, method="inclusive")[0], 1)
        assert (stats["min"], stats["max"], stats["sample_days"]) == (min(values), max(values), len(values))


# --------------------------------------------------------------------------- §7.4 drop + tiers


@pytest.mark.parametrize(
    ("median", "price", "expected"),
    [
        (500, 400, 20.0),
        (500, 600, -20.0),
        (780.5, 512, 34.4),
        (3, 2, 33.3),
        (1000, 1000, 0.0),
        (2000, 1901, 5.0),  # exactly 4.95 -> rounds half-up to 5.0
        (2000, 2099, -5.0),  # exactly -4.95 -> half away from zero
        (4000, 3802, 5.0),
    ],
)
def test_compute_drop_pct(median, price, expected):
    assert compute_drop_pct(median, price) == expected


def test_compute_drop_pct_rejects_non_positive_median():
    with pytest.raises(ValueError):
        compute_drop_pct(0, 100)


def test_rounding_happens_before_classification():
    drop = compute_drop_pct(2000, 1901)  # raw 4.95
    assert drop == 5.0
    assert classify_tier(drop) == "GOOD_DEAL"
    assert classify_tier(4.95) == "GOOD_DEAL"  # classify_tier rounds too (idempotent)
    assert classify_tier(4.94) == "TYPICAL"
    assert classify_tier(compute_drop_pct(2000, 2099)) == "ABOVE_AVG"  # -4.95 -> -5.0


@pytest.mark.parametrize(
    ("drop", "tier"),
    [
        (100.0, "STEAL"),
        (30.0, "STEAL"),
        (29.9, "GREAT_DEAL"),
        (15.0, "GREAT_DEAL"),
        (14.9, "GOOD_DEAL"),
        (5.0, "GOOD_DEAL"),
        (4.9, "TYPICAL"),
        (0.0, "TYPICAL"),
        (-4.9, "TYPICAL"),
        (-5.0, "ABOVE_AVG"),
        (-19.9, "ABOVE_AVG"),
        (-20.0, "OVERPRICED"),
        (-75.0, "OVERPRICED"),
    ],
)
def test_tier_boundaries(drop, tier):
    assert classify_tier(drop) == tier


@pytest.mark.parametrize(
    ("price", "tier"),
    [(700, "STEAL"), (850, "GREAT_DEAL"), (950, "GOOD_DEAL"), (1049, "TYPICAL"), (1050, "ABOVE_AVG"), (1200, "OVERPRICED")],
)
def test_tier_boundaries_from_prices(price, tier):
    assert classify_tier(compute_drop_pct(1000.0, price)) == tier


# --------------------------------------------------------------------------- §7.4 deal score + colors


@pytest.mark.parametrize(
    ("drop", "score"),
    [
        (0.0, 50.0),
        (40.0, 100.0),
        (60.0, 100.0),  # clamped
        (-40.0, 0.0),
        (-55.0, 0.0),  # clamped
        (20.0, 75.0),
        (5.0, 56.3),  # 56.25 rounds half-up
        (-5.0, 43.8),  # 43.75
        (16.0, 70.0),
    ],
)
def test_deal_score(drop, score):
    assert deal_score(drop) == score


def test_deal_score_custom_clamp():
    assert deal_score(10.0, clamp_pct=20) == 75.0
    assert deal_score(25.0, clamp_pct=20) == 100.0
    with pytest.raises(ValueError):
        deal_score(10.0, clamp_pct=0)


@pytest.mark.parametrize(
    ("score", "hex_color"),
    [
        (20, "#F35F41"),
        (25, "#F6713F"),
        (40, "#FBA233"),
        (43.75, "#FBAD2E"),
        (56.25, "#CFD32D"),
        (68.75, "#7FE353"),
        (70, "#78E259"),
        (87.5, "#1EE37A"),
    ],
)
def test_gradient_golden_values(score, hex_color):
    assert score_color(score) == hex_color


def test_gradient_endpoints_and_tier_centres():
    assert score_color(-10) == score_color(0) == TIER_COLORS["OVERPRICED"]
    assert score_color(150) == score_color(100) == TIER_COLORS["STEAL"]
    assert score_color(deal_score(0.0)) == TIER_COLORS["TYPICAL"]
    assert score_color(deal_score(10.0)) == TIER_COLORS["GOOD_DEAL"]
    assert score_color(deal_score(22.5)) == TIER_COLORS["GREAT_DEAL"]
    assert score_color(deal_score(-12.5)) == TIER_COLORS["ABOVE_AVG"]


def test_round_half_up():
    assert round_half_up(4.95, 1) == 5.0
    assert round_half_up(-4.95, 1) == -5.0
    assert round_half_up(56.25, 1) == 56.3
    assert round_half_up(2.5, 0) == 3.0


# --------------------------------------------------------------------------- §7.5 provisional


@pytest.mark.parametrize(
    ("km", "band"),
    [(0, 0), (2499.9, 0), (2500, 1), (4999, 1), (5000, 2), (7500, 3), (10000, 4), (12499.9, 4), (12500, 5), (19000, 5)],
)
def test_distance_band(km, band):
    assert distance_band(km) == band


def test_percentile_scores_rank_formula():
    assert percentile_scores([]) == []
    assert percentile_scores([0.3]) == [50.0]
    assert percentile_scores([1.0, 2.0, 3.0]) == [100.0, 50.0, 0.0]
    # ties share the mid-rank: (0 + 0.5*(2-1)) / 2 = 0.25 -> 75
    assert percentile_scores([1.0, 1.0, 2.0]) == [75.0, 75.0, 0.0]


def test_spread_score():
    assert spread_score(400, [400]) == 50.0  # fewer than 2 prices
    assert spread_score(500, [500, 500]) == 50.0
    assert spread_score(400, [400, 600]) == 75.0  # median 500, spread +20%
    assert spread_score(600, [400, 600]) == 25.0
    assert spread_score(100, [100, 900, 900]) == 100.0  # clamped


def _row(key: str, km: float, price: int, *, city: str | None = None, window: str = "strict") -> ProvisionalInput:
    return ProvisionalInput(key=key, city=city or key, window=window, price_usd=price, distance_km=km)


def test_provisional_single_route_is_neutral():
    out = provisional_value_scores([_row("JFK-BCN", 6000, 500)])
    assert out == {"JFK-BCN": (50.0, score_color(50.0))}


def test_provisional_uses_band_peers_when_at_least_five():
    # Five routes in band [5000,7500) with ppk 0.05..0.09, plus one far route with a tiny ppk.
    rows = [_row(f"JFK-C{i}", 6000, 300 + 60 * i) for i in range(5)]
    rows.append(_row("JFK-FAR", 15000, 150))  # different band; would rank first if pooled
    out = provisional_value_scores(rows)
    # Within its band the cheapest-per-km route ranks first: ppk_score 100, spread 50 (one price per city).
    assert out["JFK-C0"][0] == round_half_up(0.6 * 100 + 0.4 * 50, 1) == 80.0
    assert out["JFK-C4"][0] == 20.0
    assert out["JFK-C2"][0] == 50.0
    # The lone far route has < 5 band peers, so it ranks against the whole window: cheapest per km.
    assert out["JFK-FAR"][0] == 80.0
    for score, color in out.values():
        assert color == score_color(score)


def test_provisional_small_band_falls_back_to_whole_window():
    rows = [_row("JFK-A", 1000, 100), _row("JFK-B", 6000, 300), _row("JFK-C", 13000, 1300)]
    out = provisional_value_scores(rows)
    # ppk: A 0.1, B 0.05, C 0.1 -> whole-window ranks: B best (100), A & C tie (25)
    assert out["JFK-B"][0] == 80.0
    assert out["JFK-A"][0] == out["JFK-C"][0] == round_half_up(0.6 * 25 + 0.4 * 50, 1)


def test_provisional_windows_are_ranked_separately():
    strict = [_row("JFK-A", 6000, 600), _row("JFK-B", 6000, 300)]
    flex = [_row("EWR-A", 6000, 100, city="A", window="flex")]
    out = provisional_value_scores(strict + flex)
    assert out["EWR-A"][0] == 50.0  # alone in the flex window
    assert out["JFK-B"][0] == 80.0 and out["JFK-A"][0] == 20.0


def test_provisional_spread_compares_origins_of_the_same_city():
    rows = [
        _row("JFK-BCN", 6000, 400, city="BCN"),
        _row("EWR-BCN", 6000, 600, city="BCN"),
    ]
    out = provisional_value_scores(rows)
    # ppk ranks: JFK 100, EWR 0; spread vs city median 500: JFK 75, EWR 25
    assert out["JFK-BCN"][0] == round_half_up(0.6 * 100 + 0.4 * 75, 1) == 90.0
    assert out["EWR-BCN"][0] == round_half_up(0.6 * 0 + 0.4 * 25, 1) == 10.0


def test_provisional_is_identical_for_identical_inputs_regardless_of_key():
    # Equal treatment: the score depends only on price, distance, window and peers.
    a = provisional_value_scores([_row("JFK-MAD", 5800, 500), _row("JFK-TYO", 10800, 900)])
    b = provisional_value_scores([_row("JFK-XXX", 5800, 500), _row("JFK-YYY", 10800, 900)])
    assert sorted(a.values()) == sorted(b.values())
