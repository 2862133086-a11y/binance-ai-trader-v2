import pytest

from backend.strategy.funding_rate_forecast import (
    predict_next_funding_rate_ewma,
    predict_and_store_next_funding_rate_ewma,
)
from backend.market_data.funding_arbitrage_history_store import (
    FundingArbitrageHistoryStore,
)


def make_history(rates=None, *, start=1_700_000_000_000, interval_hours=8):
    rates = rates or [0.0005, 0.0007, 0.0006, 0.0008, 0.0009]
    interval_ms = interval_hours * 3_600_000
    return [
        {"timestamp_ms": start + index * interval_ms, "funding_rate": rate}
        for index, rate in enumerate(rates)
    ]


def predict(history=None, **overrides):
    history = make_history() if history is None else history
    forecast_time = history[-1]["timestamp_ms"] + 1_000
    args = {
        "symbol": "BTCUSDT",
        "history": history,
        "forecast_timestamp_ms": forecast_time,
        "target_funding_time_ms": forecast_time + 8 * 3_600_000,
        "funding_interval_hours": 8,
    }
    args.update(overrides)
    return predict_next_funding_rate_ewma(**args)


def test_ewma_forecast_uses_multiple_historical_rates_and_returns_snapshot():
    result = predict()

    assert result["status"] == "success"
    assert result["model"] == "ewma_baseline_v1"
    assert result["forecast"]["source"] == "ewma_baseline_v1"
    assert result["forecast"]["symbol"] == "BTCUSDT"
    assert result["forecast"]["timestamp_ms"] == result["forecast"]["forecast_timestamp_ms"]
    assert result["forecast"]["predicted_funding_rate"] != make_history()[-1]["funding_rate"]
    assert result["metrics"]["sample_count"] == 5
    assert "尚未经过完整样本外校准" in result["warning"]


def test_ewma_forecast_rejects_future_or_unsorted_history():
    history = make_history()
    forecast_time = history[-1]["timestamp_ms"] + 1_000
    future = [*history, {
        "timestamp_ms": forecast_time + 1,
        "funding_rate": 0.001,
    }]
    unsorted = [history[1], history[0], *history[2:]]

    assert predict(
        future,
        forecast_timestamp_ms=forecast_time,
        target_funding_time_ms=forecast_time + 8 * 3_600_000,
    )["status"] == "hold"
    assert predict(unsorted)["status"] == "hold"


def test_ewma_forecast_rejects_stale_or_insufficient_history():
    history = make_history()
    forecast_time = history[-1]["timestamp_ms"] + 4 * 8 * 3_600_000
    stale = predict(
        history,
        forecast_timestamp_ms=forecast_time,
        target_funding_time_ms=forecast_time + 8 * 3_600_000,
    )
    insufficient = predict(history[:3])

    assert stale["status"] == "hold"
    assert "过期" in stale["reason"]
    assert insufficient["status"] == "hold"
    assert "样本不足" in insufficient["reason"]


def test_ewma_forecast_rejects_invalid_rates_and_times():
    history = make_history()
    bad_rate = [*history[:-1], {
        "timestamp_ms": history[-1]["timestamp_ms"],
        "funding_rate": float("nan"),
    }]
    assert predict(bad_rate)["status"] == "hold"
    assert predict(target_funding_time_ms=1)["status"] == "hold"


@pytest.mark.parametrize("value", [True, float("inf"), "0.001"])
def test_ewma_forecast_rejects_invalid_numeric_parameters(value):
    result = predict(half_life_periods=value)
    assert result["status"] == "hold"

def test_ewma_baseline_does_not_extrapolate_beyond_next_settlement():
    history = make_history()
    forecast_time = history[-1]["timestamp_ms"] + 1_000
    result = predict(
        history,
        forecast_timestamp_ms=forecast_time,
        target_funding_time_ms=forecast_time + 2 * 8 * 3_600_000,
    )
    assert result["status"] == "hold"
    assert "不向后重复外推" in result["reason"]

def test_ewma_forecast_is_persisted_as_an_asof_snapshot():
    history = make_history()
    forecast_time = history[-1]["timestamp_ms"] + 1_000
    target_time = forecast_time + 8 * 3_600_000
    store = FundingArbitrageHistoryStore(":memory:")
    try:
        result = predict_and_store_next_funding_rate_ewma(
            store,
            symbol="BTCUSDT",
            history=history,
            forecast_timestamp_ms=forecast_time,
            target_funding_time_ms=target_time,
            funding_interval_hours=8,
        )
        assert result["status"] == "success"
        assert result["stored"]["inserted"] == 1
        snapshot = store.latest_forecast_as_of(
            "BTCUSDT",
            target_funding_time_ms=target_time,
            as_of_timestamp_ms=forecast_time,
            max_age_ms=1_000,
        )
        assert snapshot["source"] == "ewma_baseline_v1"
        assert snapshot["predicted_funding_rate"] == result["forecast"]["predicted_funding_rate"]
    finally:
        store.close()

def test_ewma_weights_history_by_elapsed_funding_intervals():
    start = 1_700_000_000_000
    interval_ms = 8 * 3_600_000
    offsets = [0, 1, 2, 3, 10]
    history = [
        {"timestamp_ms": start + offset * interval_ms, "funding_rate": rate}
        for offset, rate in zip(offsets, [0.0, 0.0, 0.0, 0.0, 0.001])
    ]
    forecast_time = history[-1]["timestamp_ms"] + 1_000
    result = predict(
        history,
        forecast_timestamp_ms=forecast_time,
        target_funding_time_ms=forecast_time + interval_ms,
        half_life_periods=1,
    )

    assert result["status"] == "success"
    assert result["forecast"]["predicted_funding_rate"] > 0.0009

