import time

from backend.strategy import funding_arbitrage_service as service
from backend.strategy.funding_rate_forecast import predict_next_funding_rate_ewma


def market_snapshot(symbol="BTCUSDT", timestamp=None, interval_hours=8):
    now = int(time.time() * 1000) if timestamp is None else timestamp
    return {
        "status": "success",
        "symbol": symbol,
        "timestamp_ms": now,
        "spot_price": 100_000.0,
        "perpetual_mark_price": 100_010.0,
        "perpetual_index_price": 100_005.0,
        "spot_perpetual_basis_rate": 0.0001,
        "observed_last_funding_rate": 0.0002,
        "predicted_funding_rate": None,
        "next_funding_time_ms": now + 60 * 60 * 1000,
        "funding_interval_hours": interval_hours,
        "funding_interval_source": "binance_default_8h",
    }


def forecast(rate=0.001, *, symbol="BTCUSDT", timestamp=None):
    return {
        "symbol": symbol,
        "predicted_funding_rate": rate,
        "timestamp_ms": int(time.time() * 1000) if timestamp is None else timestamp,
        "target_funding_time_ms": (
            int(time.time() * 1000) if timestamp is None else timestamp
        ) + 60 * 60 * 1000,
        "source": "test_forecast_model",
    }


def evaluate(rate=0.001, *, forecast_timestamp=None, **kwargs):
    defaults = {
        "forecast": forecast(rate, timestamp=forecast_timestamp),
        "holding_period_hours": 8,
        "notional_usdt": 80,
        "fee_rate": 0.00002,
        "slippage_rate": 0.00001,
        "basis_risk_buffer_rate": 0.00001,
    }
    defaults.update(kwargs)
    return service.evaluate_funding_arbitrage_symbol("BTCUSDT", **defaults)


def test_service_connects_market_snapshot_and_independent_forecast(monkeypatch):
    snapshot = market_snapshot()
    monkeypatch.setattr(service, "get_funding_arbitrage_market_snapshot", lambda symbol: snapshot)
    result = evaluate(forecast_timestamp=snapshot["timestamp_ms"])

    assert result["decision"] == "SIMULATED_CANDIDATE"
    assert result["mode"] == "research_only"
    assert result["forecast_source"] == "test_forecast_model"
    assert result["forecast_timestamp_ms"] == snapshot["timestamp_ms"]
    assert result["forecast_target_funding_time_ms"] == snapshot["next_funding_time_ms"]
    assert result["observed_last_funding_rate"] == 0.0002


def test_service_never_uses_last_funding_rate_as_prediction(monkeypatch):
    monkeypatch.setattr(service, "get_funding_arbitrage_market_snapshot", lambda symbol: market_snapshot())
    result = evaluate(forecast=None)

    assert result["decision"] == "HOLD"
    assert "预测快照" in result["reason"]


def test_negative_funding_requires_structured_borrow_confirmation(monkeypatch):
    snapshot = market_snapshot()
    monkeypatch.setattr(service, "get_funding_arbitrage_market_snapshot", lambda symbol: snapshot)
    missing = evaluate(-0.001, forecast_timestamp=snapshot["timestamp_ms"])
    assert missing["decision"] == "HOLD"

    now = snapshot["timestamp_ms"]
    confirmation = {
        "symbol": "BTCUSDT",
        "available": True,
        "timestamp_ms": now,
        "source": "borrow_availability_provider",
        "borrow_rate_per_hour": 0.00001,
    }
    result = evaluate(-0.001, forecast_timestamp=now, spot_borrow_confirmation=confirmation)
    assert result["decision"] == "SIMULATED_CANDIDATE"
    assert result["direction"] == "spot_short_perpetual_long"


def test_service_rejects_stale_or_mismatched_forecast(monkeypatch):
    snapshot = market_snapshot()
    monkeypatch.setattr(service, "get_funding_arbitrage_market_snapshot", lambda symbol: snapshot)
    stale = evaluate(forecast=forecast(timestamp=snapshot["timestamp_ms"] - 30_001))
    mismatch = evaluate(forecast=forecast(symbol="ETHUSDT", timestamp=snapshot["timestamp_ms"]))

    assert stale["decision"] == "HOLD"
    assert mismatch["decision"] == "HOLD"


def test_service_rejects_stale_borrow_confirmation(monkeypatch):
    snapshot = market_snapshot()
    monkeypatch.setattr(service, "get_funding_arbitrage_market_snapshot", lambda symbol: snapshot)
    confirmation = {
        "symbol": "BTCUSDT",
        "available": True,
        "timestamp_ms": snapshot["timestamp_ms"] - 30_001,
        "source": "borrow_provider",
        "borrow_rate_per_hour": 0.00001,
    }
    result = evaluate(-0.001, forecast_timestamp=snapshot["timestamp_ms"], spot_borrow_confirmation=confirmation)
    assert result["decision"] == "HOLD"


def test_service_returns_hold_when_public_market_data_fails(monkeypatch):
    monkeypatch.setattr(
        service,
        "get_funding_arbitrage_market_snapshot",
        lambda symbol: {"status": "error", "message": "offline"},
    )
    result = evaluate()
    assert result["decision"] == "HOLD"
    assert result["mode"] == "research_only"

def test_service_rejects_malformed_or_mismatched_market_snapshot(monkeypatch):
    snapshot = market_snapshot(symbol="ETHUSDT")
    monkeypatch.setattr(service, "get_funding_arbitrage_market_snapshot", lambda symbol: snapshot)
    mismatch = evaluate(forecast=forecast(timestamp=snapshot["timestamp_ms"]))
    assert mismatch["decision"] == "HOLD"

    malformed = market_snapshot()
    malformed.pop("funding_interval_source")
    monkeypatch.setattr(service, "get_funding_arbitrage_market_snapshot", lambda symbol: malformed)
    missing = evaluate(forecast=forecast(timestamp=malformed["timestamp_ms"]))
    assert missing["decision"] == "HOLD"

def test_negative_funding_requires_sourced_borrow_rate(monkeypatch):
    snapshot = market_snapshot()
    monkeypatch.setattr(service, "get_funding_arbitrage_market_snapshot", lambda symbol: snapshot)
    confirmation = {
        "symbol": "BTCUSDT",
        "available": True,
        "timestamp_ms": snapshot["timestamp_ms"],
        "source": "borrow_provider",
    }
    result = evaluate(
        -0.001,
        forecast_timestamp=snapshot["timestamp_ms"],
        spot_borrow_confirmation=confirmation,
    )
    assert result["decision"] == "HOLD"
    assert "借币小时利率" in result["reason"]


def test_negative_funding_rejects_borrow_rate_override_mismatch(monkeypatch):
    snapshot = market_snapshot()
    monkeypatch.setattr(service, "get_funding_arbitrage_market_snapshot", lambda symbol: snapshot)
    confirmation = {
        "symbol": "BTCUSDT",
        "available": True,
        "timestamp_ms": snapshot["timestamp_ms"],
        "source": "borrow_provider",
        "borrow_rate_per_hour": 0.00001,
    }
    result = evaluate(
        -0.001,
        forecast_timestamp=snapshot["timestamp_ms"],
        spot_borrow_confirmation=confirmation,
        spot_borrow_rate_per_hour=0.0,
    )
    assert result["decision"] == "HOLD"
    assert "不一致" in result["reason"]

def test_service_requires_per_event_forecasts_for_multi_settlement_holding(monkeypatch):
    snapshot = market_snapshot(interval_hours=4)
    monkeypatch.setattr(service, "get_funding_arbitrage_market_snapshot", lambda symbol: snapshot)
    without_schedule = evaluate(
        forecast_timestamp=snapshot["timestamp_ms"],
        holding_period_hours=8,
    )
    assert without_schedule["decision"] == "HOLD"

    next_time = snapshot["next_funding_time_ms"]
    schedule = [
        {
            "symbol": "BTCUSDT",
            "funding_time_ms": next_time,
            "predicted_funding_rate": 0.001,
            "timestamp_ms": snapshot["timestamp_ms"],
            "source": "test_forecast_model",
        },
        {
            "symbol": "BTCUSDT",
            "funding_time_ms": next_time + 4 * 60 * 60 * 1000,
            "predicted_funding_rate": 0.0008,
            "timestamp_ms": snapshot["timestamp_ms"],
            "source": "test_forecast_model",
        },
    ]
    with_schedule = evaluate(
        forecast_timestamp=snapshot["timestamp_ms"],
        holding_period_hours=8,
        forecast_schedule=schedule,
    )
    assert with_schedule["decision"] == "SIMULATED_CANDIDATE"
    assert with_schedule["funding_events"] == 2


def test_service_rejects_mismatched_first_forecast_in_schedule(monkeypatch):
    snapshot = market_snapshot(interval_hours=4)
    monkeypatch.setattr(service, "get_funding_arbitrage_market_snapshot", lambda symbol: snapshot)
    next_time = snapshot["next_funding_time_ms"]
    schedule = [
        {
            "symbol": "BTCUSDT",
            "funding_time_ms": next_time,
            "predicted_funding_rate": 0.002,
            "timestamp_ms": snapshot["timestamp_ms"],
            "source": "different-model",
        },
        {
            "symbol": "BTCUSDT",
            "funding_time_ms": next_time + 4 * 60 * 60 * 1000,
            "predicted_funding_rate": 0.0008,
            "timestamp_ms": snapshot["timestamp_ms"],
            "source": "test_forecast_model",
        },
    ]
    result = evaluate(
        forecast_timestamp=snapshot["timestamp_ms"],
        holding_period_hours=8,
        forecast_schedule=schedule,
    )
    assert result["decision"] == "HOLD"
    assert "首期" in result["reason"]

def test_ewma_research_forecast_can_feed_service_without_using_last_rate(monkeypatch):
    now = int(time.time() * 1000)
    interval_ms = 8 * 60 * 60 * 1000
    history = [
        {
            "timestamp_ms": now - (5 - index) * interval_ms,
            "funding_rate": 0.001,
        }
        for index in range(5)
    ]
    predicted = predict_next_funding_rate_ewma(
        symbol="BTCUSDT",
        history=history,
        forecast_timestamp_ms=now,
        target_funding_time_ms=now + 60 * 60 * 1000,
        funding_interval_hours=8,
    )
    assert predicted["status"] == "success"
    snapshot = market_snapshot(timestamp=now)
    monkeypatch.setattr(
        service,
        "get_funding_arbitrage_market_snapshot",
        lambda symbol: snapshot,
    )

    result = service.evaluate_funding_arbitrage_symbol(
        "BTCUSDT",
        forecast=predicted["forecast"],
        holding_period_hours=8,
        notional_usdt=80,
        fee_rate=0.00002,
        slippage_rate=0.00001,
        basis_risk_buffer_rate=0.00001,
    )

    assert result["decision"] == "SIMULATED_CANDIDATE"
    assert result["forecast_source"] == "ewma_baseline_v1"
    assert result["observed_last_funding_rate"] == 0.0002

def test_service_rejects_forecast_for_wrong_settlement_event(monkeypatch):
    snapshot = market_snapshot()
    monkeypatch.setattr(service, "get_funding_arbitrage_market_snapshot", lambda symbol: snapshot)
    wrong_target = forecast(timestamp=snapshot["timestamp_ms"])
    wrong_target["target_funding_time_ms"] += 60_000

    result = evaluate(forecast=wrong_target)
    assert result["decision"] == "HOLD"
    assert "目标结算时间" in result["reason"]

