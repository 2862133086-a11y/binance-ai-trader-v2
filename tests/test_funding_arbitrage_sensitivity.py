import pytest

from backend.backtest.funding_arbitrage_sensitivity import (
    run_funding_arbitrage_walk_forward_sensitivity,
)


ENTRY = 1_700_000_000_000


def signal(index, **overrides):
    entry = ENTRY + index * 10_000_000
    next_funding = entry + 3_600_000
    value = {
        "symbol": "BTCUSDT",
        "entry_timestamp_ms": entry,
        "exit_timestamp_ms": entry + 7_200_000,
        "forecast_timestamp_ms": entry - 1_000,
        "spot_entry_price": 100_000.0,
        "perpetual_entry_price": 100_000.0,
        "spot_exit_price": 100_000.0,
        "perpetual_exit_price": 100_000.0,
        "predicted_funding_rate": 0.001,
        "next_funding_time_ms": next_funding,
        "funding_interval_hours": 8,
        "notional_usdt": 80.0,
        "basis_risk_buffer_rate": 0.00001,
        "funding_haircut": 0.5,
        "spot_borrow_available": False,
        "spot_borrow_rate_per_hour": 0.0,
        "actual_funding_events": [{
            "timestamp_ms": next_funding,
            "funding_rate": 0.001,
            "mark_price": 100_000.0,
            "spot_price": 100_000.0,
        }],
    }
    value.update(overrides)
    return value


def test_walk_forward_parameter_sensitivity_keeps_train_and_test_separate():
    result = run_funding_arbitrage_walk_forward_sensitivity(
        [signal(i) for i in range(5)],
        parameter_grid={
            "notional_multiplier": [0.5, 1.0],
            "funding_haircut": [0.5, 0.8],
        },
        initial_balance=200,
        fee_rate=0.00002,
        slippage_rate=0.00001,
        max_notional_percent=0.5,
        train_signal_count=2,
        test_signal_count=2,
        step_signal_count=1,
    )

    assert result["status"] == "success"
    assert result["fold_count"] == 2
    assert result["parameter_count"] == 4
    assert len(result["fold_results"]) == 8
    assert result["overlapping_test_windows"] is True
    assert result["aggregation_scope"] == "walk_forward_fold_observations"
    assert result["automatic_parameter_selection"] is False
    assert result["deployment_authorized"] is False
    assert all(
        item["train"]["closed_trades"] <= 2
        and item["out_of_sample"]["closed_trades"] <= 2
        for item in result["fold_results"]
    )


def test_parameter_grid_notional_multiplier_changes_oos_sensitivity():
    result = run_funding_arbitrage_walk_forward_sensitivity(
        [signal(i) for i in range(3)],
        parameter_grid={"notional_multiplier": [0.5, 1.0]},
        initial_balance=200,
        fee_rate=0.00002,
        slippage_rate=0.00001,
        max_notional_percent=0.5,
        train_signal_count=1,
        test_signal_count=1,
    )

    smaller, larger = result["parameter_summaries"]
    assert smaller["parameters"]["notional_multiplier"] == 0.5
    assert larger["parameters"]["notional_multiplier"] == 1.0
    assert smaller["total_out_of_sample_net_profit_usdt"] < larger[
        "total_out_of_sample_net_profit_usdt"
    ]


def test_sensitivity_rejects_unknown_or_excessive_parameter_grid():
    with pytest.raises(ValueError, match="未知字段"):
        run_funding_arbitrage_walk_forward_sensitivity(
            [signal(i) for i in range(3)],
            parameter_grid={"unknown": [1]},
            train_signal_count=1,
            test_signal_count=1,
        )

    with pytest.raises(ValueError, match="不能超过100组"):
        run_funding_arbitrage_walk_forward_sensitivity(
            [signal(i) for i in range(3)],
            parameter_grid={
                "funding_haircut": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0],
                "fee_rate": [0.001, 0.002, 0.003, 0.004, 0.005, 0.006, 0.007, 0.008, 0.009, 0.01],
                "slippage_rate": [0.001, 0.002, 0.003, 0.004, 0.005, 0.006, 0.007, 0.008, 0.009, 0.01],
            },
            train_signal_count=1,
            test_signal_count=1,
        )


def test_sensitivity_rejects_insufficient_signals_and_invalid_windows():
    with pytest.raises(ValueError, match="信号数量不足"):
        run_funding_arbitrage_walk_forward_sensitivity(
            [signal(0), signal(1)],
            train_signal_count=2,
            test_signal_count=1,
        )

    with pytest.raises(ValueError, match="step_signal_count"):
        run_funding_arbitrage_walk_forward_sensitivity(
            [signal(i) for i in range(3)],
            train_signal_count=1,
            test_signal_count=1,
            step_signal_count=0,
        )


def test_sensitivity_rejects_duplicate_values_and_invalid_haircut_bounds():
    with pytest.raises(ValueError, match="不能重复"):
        run_funding_arbitrage_walk_forward_sensitivity(
            [signal(i) for i in range(3)],
            parameter_grid={"funding_haircut": [0.5, 0.5]},
            train_signal_count=1,
            test_signal_count=1,
        )
    with pytest.raises(ValueError, match="超出允许范围"):
        run_funding_arbitrage_walk_forward_sensitivity(
            [signal(i) for i in range(3)],
            parameter_grid={"funding_haircut": [0.0]},
            train_signal_count=1,
            test_signal_count=1,
        )
    with pytest.raises(ValueError, match="超出允许范围"):
        run_funding_arbitrage_walk_forward_sensitivity(
            [signal(i) for i in range(3)],
            parameter_grid={"basis_risk_buffer_rate": [0.03]},
            train_signal_count=1,
            test_signal_count=1,
        )


def test_sensitivity_rejects_unrepresentable_integer_parameter():
    with pytest.raises(ValueError, match="有限数字"):
        run_funding_arbitrage_walk_forward_sensitivity(
            [signal(i) for i in range(3)],
            parameter_grid={"fee_rate": [10 ** 1000]},
            train_signal_count=1,
            test_signal_count=1,
        )
