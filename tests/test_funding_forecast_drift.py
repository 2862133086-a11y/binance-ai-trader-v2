import pytest

from backend.backtest.funding_forecast_drift import evaluate_funding_forecast_drift


def _records(count=12, recent_error=0.001):
    start = 1_700_000_000_000
    forecasts = []
    actuals = []
    for index in range(count):
        target = start + (index + 1) * 8 * 3_600_000
        actual = 0.001
        error = 0.00001 if index < count // 2 else recent_error
        forecasts.append({"symbol": "BTCUSDT", "target_funding_time_ms": target,
            "forecast_timestamp_ms": target - 3_600_000,
            "predicted_funding_rate": actual + error, "source": "model-v1"})
        actuals.append({"symbol": "BTCUSDT", "timestamp_ms": target, "funding_rate": actual})
    return forecasts, actuals


def test_drift_detects_recent_error_increase_using_unique_targets():
    forecasts, actuals = _records()
    # Extra older snapshot for one target must not count as a second event.
    duplicate_target = dict(forecasts[0])
    duplicate_target["forecast_timestamp_ms"] -= 1_000
    forecasts.insert(0, duplicate_target)
    result = evaluate_funding_forecast_drift(
        forecasts, actuals, baseline_events=5, recent_events=5,
        minimum_mae_increase=0.0001, mae_increase_ratio=1.5,
    )
    assert result["status"] == "success"
    assert result["matched_unique_events"] == 12
    assert result["drift_detected"] is True
    assert result["trading_authorized"] is False


def test_drift_returns_insufficient_data_without_auto_action():
    forecasts, actuals = _records(8)
    result = evaluate_funding_forecast_drift(
        forecasts, actuals, baseline_events=5, recent_events=5,
    )
    assert result["status"] == "insufficient_data"
    assert result["drift_detected"] is False


def test_drift_rejects_future_forecast_and_mixed_symbols():
    forecasts, actuals = _records()
    forecasts[0]["forecast_timestamp_ms"] = forecasts[0]["target_funding_time_ms"]
    assert evaluate_funding_forecast_drift(forecasts, actuals)["status"] == "error"
    forecasts, actuals = _records()
    actuals[-1]["symbol"] = "ETHUSDT"
    assert evaluate_funding_forecast_drift(forecasts, actuals)["status"] == "error"


def test_drift_rejects_invalid_thresholds():
    forecasts, actuals = _records()
    result = evaluate_funding_forecast_drift(
        forecasts, actuals, mae_increase_ratio=float("nan"),
    )
    assert result["status"] == "error"
