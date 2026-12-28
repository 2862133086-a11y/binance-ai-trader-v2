import pytest

from backend.strategy.altcoin_anomaly_score_v2 import (
    REQUIRED_METRICS,
    REQUIRED_TIMESTAMP_SOURCES,
    WEIGHTS,
    derive_price_volume_metrics,
    score_altcoin_anomaly_v2,
)


def complete_timestamps(now_ms=1760000000000):
    return {key: now_ms for key in REQUIRED_TIMESTAMP_SOURCES}


def complete_metrics():
    return {
        "price_change_percent": 10.0,
        "realized_volatility_ratio": 2.0,
        "volume_ratio": 3.0,
        "moving_average_deviation_percent": 7.5,
        "open_interest_change_percent": 10.0,
        "taker_buy_ratio": 0.75,
        "funding_rate": 0.0005,
        "long_short_ratio": 1.75,
        "order_book_depth_change_percent": -25.0,
        "spread_change_percent": 50.0,
    }


def test_weights_total_100():
    assert sum(WEIGHTS.values()) == 100.0


def test_complete_metrics_produce_bounded_score_and_direction():
    result = score_altcoin_anomaly_v2(
        complete_metrics(),
        timestamps_ms=complete_timestamps(),
        now_ms=1760000000000,
    )
    assert result["status"] == "success"
    assert 0 <= result["anomaly_score"] <= 100
    assert sum(result["score_components"].values()) == result["anomaly_score"]
    assert result["direction"] == "up"
    assert result["research_only"] is True
    assert result["short_executable"] is False


def test_down_direction_is_independent_of_strength():
    metrics = complete_metrics()
    metrics["price_change_percent"] = -10
    result = score_altcoin_anomaly_v2(
        metrics,
        timestamps_ms=complete_timestamps(),
        now_ms=1760000000000,
    )
    assert result["direction"] == "down"
    assert result["anomaly_score"] > 0


def test_missing_metric_fails_closed_without_zero_filling():
    metrics = complete_metrics()
    metrics.pop("funding_rate")
    result = score_altcoin_anomaly_v2(
        metrics,
        timestamps_ms=complete_timestamps(),
        now_ms=1760000000000,
    )
    assert result["status"] == "incomplete"
    assert result["anomaly_score"] is None
    assert result["missing_metrics"] == ["funding_rate"]


@pytest.mark.parametrize("value", [True, float("nan"), float("inf"), "1"])
def test_invalid_metric_fails_closed(value):
    metrics = complete_metrics()
    metrics["volume_ratio"] = value
    result = score_altcoin_anomaly_v2(
        metrics,
        timestamps_ms=complete_timestamps(),
        now_ms=1760000000000,
    )
    assert result["status"] == "invalid_data"
    assert result["anomaly_score"] is None


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("taker_buy_ratio", 1.1),
        ("taker_buy_ratio", -0.1),
        ("long_short_ratio", 0),
        ("realized_volatility_ratio", -1),
        ("order_book_depth_change_percent", -101),
        ("spread_change_percent", -101),
    ],
)
def test_out_of_range_metric_fails_closed(key, value):
    metrics = complete_metrics()
    metrics[key] = value
    result = score_altcoin_anomaly_v2(
        metrics,
        timestamps_ms=complete_timestamps(),
        now_ms=1760000000000,
    )
    assert result["status"] == "invalid_data"
    assert result["anomaly_score"] is None


def test_all_metric_inputs_are_explicitly_required():
    assert len(REQUIRED_METRICS) == 10


def test_score_rejects_stale_and_future_source_timestamps():
    timestamps = complete_timestamps()
    timestamps["order_book"] -= 91_000
    result = score_altcoin_anomaly_v2(
        complete_metrics(), timestamps_ms=timestamps, now_ms=1760000000000
    )
    assert result["status"] == "stale_data"
    assert result["stale_sources"] == ["order_book"]

    timestamps = complete_timestamps()
    timestamps["crowding"] += 120_000
    result = score_altcoin_anomaly_v2(
        complete_metrics(), timestamps_ms=timestamps, now_ms=1760000000000
    )
    assert result["status"] == "stale_data"
    assert result["future_sources"] == ["crowding"]


def test_score_requires_timestamp_for_every_source():
    timestamps = complete_timestamps()
    timestamps.pop("funding")
    result = score_altcoin_anomaly_v2(
        complete_metrics(), timestamps_ms=timestamps, now_ms=1760000000000
    )
    assert result["status"] == "incomplete"
    assert result["missing_timestamps"] == ["funding"]


def test_derive_price_volume_metrics_from_closed_klines():
    candles = []
    for index in range(100):
        close = 100 + index * 0.05
        candles.append({
            "close": close,
            "volume": 100 if index < 80 else 250,
            "taker_buy_base_volume": 150 if index >= 88 else 50,
            "close_time": 1760000000000 - (99 - index) * 300000,
        })
    result = derive_price_volume_metrics(candles)
    assert result["status"] == "success"
    assert result["metrics"]["price_change_percent"] > 0
    assert result["metrics"]["volume_ratio"] > 1
    assert result["metrics"]["taker_buy_ratio"] > 0.5
    assert result["timestamp_ms"] == candles[-1]["close_time"]


def test_one_hour_direction_uses_ma20_slope_not_latest_price_change():
    rising = []
    for index in range(100):
        close = 100 + index * 0.1
        rising.append({
            "close": close,
            "volume": 100,
            "taker_buy_base_volume": 50,
            "close_time": 1760000000000 - (99 - index) * 300000,
        })
    rising_result = derive_price_volume_metrics(rising)
    assert rising_result["direction"] == "up"
    assert rising_result["direction_method"] == "ma20_slope_over_1h_using_closed_5m_bars"

    falling = []
    for index in range(100):
        close = 120 - index * 0.1
        falling.append({
            "close": close,
            "volume": 100,
            "taker_buy_base_volume": 50,
            "close_time": 1760000000000 - (99 - index) * 300000,
        })
    # A final one-bar bounce must not override the still-falling MA20 slope.
    falling[-1]["close"] = falling[-2]["close"] + 0.01
    falling_result = derive_price_volume_metrics(falling)
    assert falling_result["direction"] == "down"


def test_derive_price_volume_metrics_requires_taker_buy_volume():
    candles = []
    for index in range(100):
        candles.append({
            "close": 100 + index * 0.05,
            "volume": 100,
            "taker_buy_base_volume": 50,
            "close_time": 1760000000000 - (99 - index) * 300000,
        })
    candles[-1]["taker_buy_base_volume"] = None
    result = derive_price_volume_metrics(candles)
    assert result["status"] == "incomplete"
    assert result["missing_metrics"] == ["taker_buy_base_volume"]
