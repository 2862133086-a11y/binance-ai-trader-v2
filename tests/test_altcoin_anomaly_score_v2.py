import pytest

from backend.strategy.altcoin_anomaly_score_v2 import (
    REQUIRED_METRICS,
    WEIGHTS,
    score_altcoin_anomaly_v2,
)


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
    result = score_altcoin_anomaly_v2(complete_metrics())
    assert result["status"] == "success"
    assert 0 <= result["anomaly_score"] <= 100
    assert sum(result["score_components"].values()) == result["anomaly_score"]
    assert result["direction"] == "up"
    assert result["research_only"] is True
    assert result["short_executable"] is False


def test_down_direction_is_independent_of_strength():
    metrics = complete_metrics()
    metrics["price_change_percent"] = -10
    result = score_altcoin_anomaly_v2(metrics)
    assert result["direction"] == "down"
    assert result["anomaly_score"] > 0


def test_missing_metric_fails_closed_without_zero_filling():
    metrics = complete_metrics()
    metrics.pop("funding_rate")
    result = score_altcoin_anomaly_v2(metrics)
    assert result["status"] == "incomplete"
    assert result["anomaly_score"] is None
    assert result["missing_metrics"] == ["funding_rate"]


@pytest.mark.parametrize("value", [True, float("nan"), float("inf"), "1"])
def test_invalid_metric_fails_closed(value):
    metrics = complete_metrics()
    metrics["volume_ratio"] = value
    result = score_altcoin_anomaly_v2(metrics)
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
    result = score_altcoin_anomaly_v2(metrics)
    assert result["status"] == "invalid_data"
    assert result["anomaly_score"] is None


def test_all_metric_inputs_are_explicitly_required():
    assert len(REQUIRED_METRICS) == 10
