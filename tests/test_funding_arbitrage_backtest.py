import pytest

from backend.backtest.funding_arbitrage_backtest import run_funding_arbitrage_backtest


ENTRY = 1_700_000_000_000
NEXT_FUNDING = ENTRY + 3_600_000
EXIT = ENTRY + 7_200_000


def signal(**overrides):
    value = {
        "symbol": "BTCUSDT",
        "entry_timestamp_ms": ENTRY,
        "exit_timestamp_ms": EXIT,
        "forecast_timestamp_ms": ENTRY - 1_000,
        "spot_entry_price": 100_000.0,
        "perpetual_entry_price": 100_000.0,
        "spot_exit_price": 100_000.0,
        "perpetual_exit_price": 100_000.0,
        "predicted_funding_rate": 0.001,
        "next_funding_time_ms": NEXT_FUNDING,
        "funding_interval_hours": 8,
        "notional_usdt": 80.0,
        "basis_risk_buffer_rate": 0.00001,
        "funding_haircut": 0.5,
        "spot_borrow_available": False,
        "spot_borrow_rate_per_hour": 0.0,
        "actual_funding_events": [
            {
                "timestamp_ms": NEXT_FUNDING,
                "funding_rate": 0.001,
                "mark_price": 100_000.0,
                "spot_price": 100_000.0,
            }
        ],
    }
    value.update(overrides)
    return value


def run(signals):
    return run_funding_arbitrage_backtest(
        signals,
        initial_balance=200,
        fee_rate=0.00002,
        slippage_rate=0.00001,
        max_notional_percent=0.5,
    )


def test_event_driven_backtest_books_actual_funding_after_entry():
    result = run([signal()])

    assert result["status"] == "success"
    assert result["mode"] == "historical_paper_backtest"
    assert result["closed_trades"] == 1
    assert result["trades"][0]["actual_funding_events"] == 1
    assert result["trades"][0]["funding_income_usdt"] > 0
    assert result["final_balance"] > 200
    assert len(result["equity_curve"]) == 3
    assert result["equity_curve_timestamps_ms"] == [NEXT_FUNDING, EXIT]


def test_backtest_rejects_missing_actual_settlement_event():
    with pytest.raises(ValueError, match="缺失"):
        run([signal(actual_funding_events=[])])


def test_backtest_rejects_settlement_event_with_wrong_timestamp():
    bad = signal(actual_funding_events=[{
        "timestamp_ms": NEXT_FUNDING + 1,
        "funding_rate": 0.001,
        "mark_price": 100_000.0,
    }])
    with pytest.raises(ValueError, match="错位"):
        run([bad])


def test_backtest_rejects_forecast_snapshot_from_after_entry():
    with pytest.raises(ValueError, match="时间顺序"):
        run([signal(forecast_timestamp_ms=ENTRY + 1)])


def test_backtest_rejects_overlapping_or_unsorted_trades():
    first = signal()
    second = signal(
        entry_timestamp_ms=ENTRY + 1_000,
        exit_timestamp_ms=EXIT + 1_000,
        forecast_timestamp_ms=ENTRY,
        next_funding_time_ms=ENTRY + 3_601_000,
        actual_funding_events=[{
            "timestamp_ms": ENTRY + 3_601_000,
            "funding_rate": 0.001,
            "mark_price": 100_000.0,
            "spot_price": 100_000.0,
        }],
    )
    with pytest.raises(ValueError, match="不得重叠"):
        run([first, second])


def test_backtest_skips_zero_or_unprofitable_forecast():
    result = run([signal(predicted_funding_rate=0.0)])
    assert result["closed_trades"] == 0
    assert result["skipped_signals"] == 1
    assert result["final_balance"] == 200


def test_backtest_does_not_use_actual_rate_to_make_entry_decision():
    # 预测值不足以覆盖成本，尽管未来实际结算费率很高，也不能回头改变入场决策。
    result = run([signal(
        predicted_funding_rate=0.000001,
        actual_funding_events=[{
            "timestamp_ms": NEXT_FUNDING,
            "funding_rate": 0.01,
            "mark_price": 100_000.0,
            "spot_price": 100_000.0,
        }],
    )])
    assert result["closed_trades"] == 0
    assert result["skipped_signals"] == 1

def test_negative_funding_backtest_requires_spot_prices_for_borrow_cost():
    negative = signal(
        predicted_funding_rate=-0.001,
        spot_borrow_available=True,
        spot_borrow_rate_per_hour=0.00001,
        actual_funding_events=[{
            "timestamp_ms": NEXT_FUNDING,
            "funding_rate": -0.001,
            "mark_price": 100_000.0,
            "spot_price": 99_000.0,
        }],
    )
    result = run([negative])
    assert result["closed_trades"] == 1
    assert result["trades"][0]["borrow_cost_usdt"] > 0


def test_negative_funding_backtest_rejects_missing_spot_settlement_price():
    negative = signal(
        predicted_funding_rate=-0.001,
        spot_borrow_available=True,
        spot_borrow_rate_per_hour=0.00001,
        actual_funding_events=[{
            "timestamp_ms": NEXT_FUNDING,
            "funding_rate": -0.001,
            "mark_price": 100_000.0,
        }],
    )
    with pytest.raises(ValueError, match="缺少有效现货价格"):
        run([negative])

def test_negative_funding_backtest_requires_explicit_borrow_rate():
    negative = signal(
        predicted_funding_rate=-0.001,
        spot_borrow_available=True,
        actual_funding_events=[{
            "timestamp_ms": NEXT_FUNDING,
            "funding_rate": -0.001,
            "mark_price": 100_000.0,
            "spot_price": 100_000.0,
        }],
    )
    negative.pop("spot_borrow_rate_per_hour")
    with pytest.raises(ValueError, match="借币小时利率"):
        run([negative])


def test_negative_funding_backtest_requires_borrow_availability():
    negative = signal(
        predicted_funding_rate=-0.001,
        spot_borrow_rate_per_hour=0.00001,
        actual_funding_events=[{
            "timestamp_ms": NEXT_FUNDING,
            "funding_rate": -0.001,
            "mark_price": 100_000.0,
            "spot_price": 100_000.0,
        }],
    )
    with pytest.raises(ValueError, match="未确认现货借币"):
        run([negative])

