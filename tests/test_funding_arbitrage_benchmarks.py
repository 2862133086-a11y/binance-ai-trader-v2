"""资金费率套利同区间基准比较测试。"""

import pytest

from backend.backtest.funding_arbitrage_benchmarks import (
    compare_funding_arbitrage_to_benchmarks,
)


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
        "actual_funding_events": [{
            "timestamp_ms": NEXT_FUNDING,
            "funding_rate": 0.001,
            "mark_price": 100_000.0,
            "spot_price": 100_000.0,
        }],
    }
    value.update(overrides)
    return value


def run(signals, **overrides):
    config = {
        "initial_balance": 200.0,
        "fee_rate": 0.00002,
        "slippage_rate": 0.00001,
        "max_notional_percent": 0.5,
    }
    config.update(overrides)
    return compare_funding_arbitrage_to_benchmarks(signals, **config)


def test_benchmark_comparison_includes_cash_spot_and_price_only_controls():
    result = run([signal()])

    assert result["status"] == "success"
    assert result["mode"] == "same_period_cost_adjusted_benchmark_comparison"
    by_name = {item["benchmark"]: item for item in result["benchmarks"]}
    assert set(by_name) == {
        "funding_arbitrage",
        "cash",
        "spot_long",
        "delta_neutral_price_and_cost_without_funding",
    }
    assert by_name["funding_arbitrage"]["net_profit_usdt"] > 0
    assert by_name["cash"]["net_profit_usdt"] == 0
    assert by_name["spot_long"]["net_profit_usdt"] < 0
    assert by_name["delta_neutral_price_and_cost_without_funding"]["net_profit_usdt"] < 0
    assert result["automatic_strategy_selection"] is False
    assert result["deployment_authorized"] is False


def test_spot_long_benchmark_reflects_directional_price_move_after_costs():
    result = run([
        signal(
            spot_exit_price=105_000.0,
            perpetual_exit_price=105_000.0,
        )
    ])

    by_name = {item["benchmark"]: item for item in result["benchmarks"]}
    assert by_name["spot_long"]["net_profit_usdt"] > 0
    assert by_name["spot_long"]["closed_trades"] == 1
    assert by_name["spot_long"]["max_drawdown_percent"] == 0


def test_higher_execution_costs_reduce_spot_directional_benchmark():
    low_cost = run([signal()])
    high_cost = run(
        [signal()],
        fee_rate=0.001,
        slippage_rate=0.001,
    )

    low_spot = next(
        item for item in low_cost["benchmarks"]
        if item["benchmark"] == "spot_long"
    )
    high_spot = next(
        item for item in high_cost["benchmarks"]
        if item["benchmark"] == "spot_long"
    )
    assert high_spot["net_profit_usdt"] < low_spot["net_profit_usdt"]


def test_benchmark_comparison_rejects_invalid_signal_data():
    with pytest.raises(ValueError):
        run([signal(spot_exit_price=0)])
