import pytest

from backend.strategy.altcoin_anomaly_score_v2 import (
    REQUIRED_METRICS,
    REQUIRED_TIMESTAMP_SOURCES,
    WEIGHTS,
    derive_price_volume_metrics,
    derive_three_day_quote_volume_ratio,
    score_altcoin_anomaly_v2,
)


NOW = 1760000000000


def complete_timestamps(now_ms=NOW):
    return {key: now_ms for key in REQUIRED_TIMESTAMP_SOURCES}


def complete_metrics():
    return {
        "volume_ratio": 5.0,
        "volume_change_ratio": 5.0,
        "price_change_percent": 20.0,
        "relative_strength_percent": 10.0,
        "open_interest_change_percent": 20.0,
        "taker_buy_ratio": 0.75,
        "order_book_depth_change_percent": 50.0,
        "spread_change_percent": 100.0,
        "realized_volatility_ratio": 3.0,
        "range_breakout_percent": 3.0,
        "ma20_deviation_percent": 0.5,
        "ma50_deviation_percent": 0.5,
        "three_day_quote_volume_ratio": 3.0,
    }


def test_v22_weights_are_exactly_the_confirmed_eight_factors():
    assert list(WEIGHTS.values()) == [14.0, 10.0, 12.0, 13.0, 10.0, 12.0, 10.0, 19.0]
    assert sum(WEIGHTS.values()) == 100.0
    assert len(REQUIRED_METRICS) == 13


def test_all_factors_at_their_caps_produce_100_points():
    result = score_altcoin_anomaly_v2(
        complete_metrics(), timestamps_ms=complete_timestamps(), now_ms=NOW
    )
    assert result["status"] == "success"
    assert result["model_version"] == "2.2"
    assert result["anomaly_score"] == 100.0
    assert result["raw_score"] == 100.0
    assert result["data_quality_deduction"] == 0
    assert result["data_quality_grade"] == "A"
    assert result["overall_grade"] == "S"
    assert result["ranking_eligible"] is True
    assert sum(result["score_components"].values()) == 100.0
    assert list(result["score_components"].values()) == [14, 10, 12, 13, 10, 12, 10, 19]
    assert result["research_only"] is True
    assert result["short_executable"] is False


@pytest.mark.parametrize(
    ("distance", "expected"),
    [(0.5, 10), (0.75, 8), (1.5, 6), (2.5, 4), (4.0, 2), (5.01, 0)],
)
def test_ma20_ma50_deviation_tiers_are_exact(distance, expected):
    metrics = complete_metrics()
    metrics["ma20_deviation_percent"] = distance
    metrics["ma50_deviation_percent"] = distance
    result = score_altcoin_anomaly_v2(
        metrics, timestamps_ms=complete_timestamps(), now_ms=NOW
    )
    assert result["score_components"]["ma_deviation"] == expected


@pytest.mark.parametrize(
    ("ratio", "expected"),
    [(0.5, 0), (1.0, 0), (1.5, 4.75), (2.0, 9.5), (2.5, 14.25), (3.0, 19), (4.0, 19)],
)
def test_three_day_quote_volume_score_is_linear_and_has_no_below_one_penalty(ratio, expected):
    metrics = complete_metrics()
    metrics["three_day_quote_volume_ratio"] = ratio
    result = score_altcoin_anomaly_v2(
        metrics, timestamps_ms=complete_timestamps(), now_ms=NOW
    )
    assert result["score_components"]["three_day_quote_volume_expansion"] == expected


def test_funding_and_crowding_are_not_required_or_scored():
    metrics = complete_metrics()
    metrics["funding_rate"] = 0.0001
    metrics["long_short_ratio"] = 2.0
    result = score_altcoin_anomaly_v2(
        metrics, timestamps_ms=complete_timestamps(), now_ms=NOW
    )
    assert result["status"] == "success"
    assert "crowding_funding" not in result["score_components"]


def test_missing_required_metric_fails_closed_without_zero_filling():
    metrics = complete_metrics()
    metrics.pop("three_day_quote_volume_ratio")
    result = score_altcoin_anomaly_v2(
        metrics, timestamps_ms=complete_timestamps(), now_ms=NOW
    )
    assert result["status"] == "incomplete"
    assert result["anomaly_score"] is None
    assert result["missing_metrics"] == ["three_day_quote_volume_ratio"]
    assert result["data_quality_deduction"] == 8
    assert result["data_quality_grade"] == "D"
    assert result["ranking_eligible"] is False


@pytest.mark.parametrize("value", [True, float("nan"), float("inf"), "1"])
def test_invalid_metric_fails_closed(value):
    metrics = complete_metrics()
    metrics["volume_ratio"] = value
    result = score_altcoin_anomaly_v2(
        metrics, timestamps_ms=complete_timestamps(), now_ms=NOW
    )
    assert result["status"] == "invalid_data"
    assert result["anomaly_score"] is None


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("order_book_depth_change_percent", -101),
        ("spread_change_percent", -101),
        ("three_day_quote_volume_ratio", -0.1),
    ],
)
def test_invalid_critical_metric_fails_closed(key, value):
    metrics = complete_metrics()
    metrics[key] = value
    result = score_altcoin_anomaly_v2(
        metrics, timestamps_ms=complete_timestamps(), now_ms=NOW
    )
    assert result["status"] == "invalid_data"
    assert result["anomaly_score"] is None
    assert result["ranking_eligible"] is False


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("taker_buy_ratio", 1.1),
        ("taker_buy_ratio", -0.1),
        ("realized_volatility_ratio", -1),
        ("ma20_deviation_percent", -0.1),
        ("range_breakout_percent", -0.1),
    ],
)
def test_invalid_noncritical_metric_is_penalized_without_reweighting(key, value):
    metrics = complete_metrics()
    metrics[key] = value
    result = score_altcoin_anomaly_v2(
        metrics, timestamps_ms=complete_timestamps(), now_ms=NOW
    )
    assert result["status"] == "success"
    assert result["ranking_eligible"] is True
    assert result["data_quality_deduction"] == 3
    assert result["data_quality_grade"] == "B"



def test_noncritical_missing_factor_keeps_fixed_weights_and_applies_quality_deduction():
    metrics = complete_metrics()
    metrics.pop("relative_strength_percent")
    result = score_altcoin_anomaly_v2(
        metrics, timestamps_ms=complete_timestamps(), now_ms=NOW
    )
    assert result["status"] == "success"
    assert result["ranking_eligible"] is True
    assert result["missing_metrics"] == ["relative_strength_percent"]
    assert result["score_components"]["price_relative_strength"] == 5.0
    assert result["data_quality_deduction"] == 3
    assert result["final_score"] == result["raw_score"] - 3
    assert result["data_quality_grade"] == "B"


def test_multiple_noncritical_missing_metrics_downgrade_quality_to_c():
    metrics = complete_metrics()
    metrics.pop("relative_strength_percent")
    metrics.pop("taker_buy_ratio")
    result = score_altcoin_anomaly_v2(
        metrics, timestamps_ms=complete_timestamps(), now_ms=NOW
    )
    assert result["status"] == "success"
    assert result["ranking_eligible"] is True
    assert result["data_quality_deduction"] == 5
    assert result["data_quality_grade"] == "C"


def test_duplicate_quality_flags_are_deducted_once_and_severe_flags_block_ranking():
    result = score_altcoin_anomaly_v2(
        complete_metrics(), timestamps_ms=complete_timestamps(),
        now_ms=NOW, quality_flags=["non_core_delay", "non_core_delay"],
    )
    assert result["data_quality_deduction"] == 2
    assert result["data_quality_grade"] == "B"

    blocked = score_altcoin_anomaly_v2(
        complete_metrics(), timestamps_ms=complete_timestamps(),
        now_ms=NOW, quality_flags={"trade_kline_mismatch": 20},
    )
    assert blocked["status"] == "invalid_data"
    assert blocked["ranking_eligible"] is False
    assert blocked["data_quality_deduction"] == 20
    assert blocked["data_quality_grade"] == "D"

    capped = score_altcoin_anomaly_v2(
        complete_metrics(), timestamps_ms=complete_timestamps(),
        now_ms=NOW,
        quality_flags={
            "trade_kline_mismatch": 20,
            "suspected_manipulation": 30,
        },
    )
    assert capped["data_quality_deduction"] == 30
    assert capped["ranking_eligible"] is False

def test_score_rejects_stale_and_future_source_timestamps():
    timestamps = complete_timestamps()
    timestamps["order_book"] -= 91_000
    result = score_altcoin_anomaly_v2(
        complete_metrics(), timestamps_ms=timestamps, now_ms=NOW
    )
    assert result["status"] == "stale_data"
    assert result["stale_sources"] == ["order_book"]

    timestamps = complete_timestamps()
    timestamps["quote_volume_3d"] += 120_000
    result = score_altcoin_anomaly_v2(
        complete_metrics(), timestamps_ms=timestamps, now_ms=NOW
    )
    assert result["status"] == "stale_data"
    assert result["future_sources"] == ["quote_volume_3d"]


def test_score_requires_timestamp_for_every_v22_source():
    timestamps = complete_timestamps()
    timestamps.pop("open_interest")
    result = score_altcoin_anomaly_v2(
        complete_metrics(), timestamps_ms=timestamps, now_ms=NOW
    )
    assert result["status"] == "incomplete"
    assert result["missing_timestamps"] == ["open_interest"]


def make_closed_klines():
    candles = []
    for index in range(100):
        close = 100 + index * 0.05
        candles.append({
            "high": close + 1,
            "low": close - 1,
            "close": close,
            "volume": 100 if index < 80 else 250,
            "taker_buy_base_volume": 150 if index >= 88 else 50,
            "close_time": NOW - (99 - index) * 300000,
        })
    return candles


def test_derive_price_volume_metrics_includes_ma_direction_and_breakout():
    candles = make_closed_klines()
    result = derive_price_volume_metrics(candles)
    assert result["status"] == "success"
    assert result["metrics"]["price_change_percent"] > 0
    assert result["metrics"]["volume_ratio"] > 1
    assert result["metrics"]["taker_buy_ratio"] > 0.5
    assert result["metrics"]["ma20_deviation_percent"] >= 0
    assert result["metrics"]["ma50_deviation_percent"] >= 0
    assert result["metrics"]["range_breakout_percent"] >= 0
    assert result["direction"] == "up"
    assert result["timestamp_ms"] == candles[-1]["close_time"]


def test_derive_price_volume_metrics_keeps_core_data_when_taker_buy_volume_missing():
    candles = make_closed_klines()
    candles[-1]["taker_buy_base_volume"] = None
    result = derive_price_volume_metrics(candles)
    assert result["status"] == "success"
    assert result["metrics"]["taker_buy_ratio"] is None


def make_five_day_quote_volume_klines(now_ms, daily_totals):
    day_ms = 24 * 60 * 60 * 1000
    candle_ms = 15 * 60 * 1000
    current_day = (now_ms // day_ms) * day_ms
    first_day = current_day - 4 * day_ms
    candles = []
    for day_index, daily_total in enumerate(daily_totals):
        day_start = first_day + day_index * day_ms
        for candle_index in range(96):
            open_time = day_start + candle_index * candle_ms
            candles.append({
                "open_time": open_time,
                "close_time": open_time + candle_ms - 1,
                "quote_volume": daily_total / 96,
            })
    return candles


def test_three_day_quote_volume_compares_completed_utc_day_with_prior_three():
    day_ms = 24 * 60 * 60 * 1000
    now_ms = (NOW // day_ms) * day_ms + 10 * 60 * 60 * 1000
    candles = make_five_day_quote_volume_klines(now_ms, [100, 200, 300, 600])
    result = derive_three_day_quote_volume_ratio(candles, now_ms=now_ms)
    assert result["status"] == "success"
    assert result["current_day_quote_usdt"] == pytest.approx(600)
    assert result["prior_three_day_quote_usdt"] == pytest.approx([100, 200, 300])
    assert result["three_day_average_quote_usdt"] == pytest.approx(200)
    assert result["ratio"] == pytest.approx(3)
    assert result["comparison_day_utc_ms"] == (now_ms // day_ms) * day_ms - day_ms


def test_three_day_quote_volume_linear_score_and_no_penalty_below_baseline():
    day_ms = 24 * 60 * 60 * 1000
    now_ms = (NOW // day_ms) * day_ms + 10 * 60 * 60 * 1000
    below = derive_three_day_quote_volume_ratio(
        make_five_day_quote_volume_klines(now_ms, [100, 100, 100, 80]),
        now_ms=now_ms,
    )
    assert below["status"] == "success"
    assert below["ratio"] == pytest.approx(0.8)
    assert below["score"] == 0

    linear = derive_three_day_quote_volume_ratio(
        make_five_day_quote_volume_klines(now_ms, [100, 100, 100, 200]),
        now_ms=now_ms,
    )
    assert linear["ratio"] == pytest.approx(2)
    assert linear["score"] == pytest.approx(9.5)


def test_three_day_quote_volume_rejects_incomplete_utc_day_and_gaps():
    day_ms = 24 * 60 * 60 * 1000
    now_ms = (NOW // day_ms) * day_ms + 10 * 60 * 60 * 1000
    candles = make_five_day_quote_volume_klines(now_ms, [100, 100, 100, 300])
    assert derive_three_day_quote_volume_ratio(candles[:-1], now_ms=now_ms)["status"] == "incomplete"
    candles[100]["open_time"] += 900000
    assert derive_three_day_quote_volume_ratio(candles, now_ms=now_ms)["status"] == "invalid_data"

