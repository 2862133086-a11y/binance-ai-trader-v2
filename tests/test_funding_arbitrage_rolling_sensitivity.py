"""资金费率套利滚动参数敏感性测试。"""

import pytest

from backend.backtest.funding_arbitrage_rolling_sensitivity import (
    run_funding_arbitrage_rolling_sensitivity,
)


BASE_TIME = 1_700_000_000_000


def signals(count=6):
    result = []
    for index in range(count):
        entry = BASE_TIME + index * 10 * 3_600_000
        funding_time = entry + 3_600_000
        result.append({
            "symbol": "BTCUSDT",
            "entry_timestamp_ms": entry,
            "exit_timestamp_ms": entry + 2 * 3_600_000,
            "forecast_timestamp_ms": entry - 1_000,
            "spot_entry_price": 100_000.0,
            "perpetual_entry_price": 100_000.0,
            "spot_exit_price": 100_000.0,
            "perpetual_exit_price": 100_000.0,
            "predicted_funding_rate": 0.001,
            "next_funding_time_ms": funding_time,
            "funding_interval_hours": 8,
            "notional_usdt": 80.0,
            "basis_risk_buffer_rate": 0.00001,
            "funding_haircut": 0.5,
            "spot_borrow_available": False,
            "spot_borrow_rate_per_hour": 0.0,
            "actual_funding_events": [{
                "timestamp_ms": funding_time,
                "funding_rate": 0.001,
                "mark_price": 100_000.0,
                "spot_price": 100_000.0,
            }],
        })
    return result


def test_rolling_sensitivity_evaluates_parameter_sets_on_same_windows():
    result = run_funding_arbitrage_rolling_sensitivity(
        signals(),
        {
            "fee_rate": [0.00002, 0.0005],
            "funding_haircut": [0.5, 1.0],
        },
        window_size=2,
        step_size=2,
        minimum_folds=3,
        fee_rate=0.00002,
        slippage_rate=0.00001,
    )

    assert result["status"] == "success"
    assert result["window_count"] == 3
    assert result["overlapping_windows"] is False
    assert len(result["parameter_sets"]) == 4
    assert all(item["folds"] == 3 for item in result["parameter_sets"])
    assert result["selected_parameters"] is None
    assert result["automatic_strategy_selection"] is False
    assert result["deployment_authorized"] is False


def test_rolling_sensitivity_marks_overlapping_windows_as_repeated_observations():
    result = run_funding_arbitrage_rolling_sensitivity(
        signals(),
        {},
        window_size=2,
        step_size=1,
        minimum_folds=3,
    )

    assert result["window_count"] == 5
    assert result["overlapping_windows"] is True
    assert result["window_observation_scope"] == "overlapping_fold_observations"


def test_rolling_sensitivity_rejects_insufficient_windows_and_bad_grid():
    with pytest.raises(ValueError, match="窗口不足"):
        run_funding_arbitrage_rolling_sensitivity(
            signals(4), {}, window_size=2, minimum_folds=3,
        )
    with pytest.raises(ValueError, match="未知参数"):
        run_funding_arbitrage_rolling_sensitivity(
            signals(), {"auto_promote": [1]}, window_size=2,
        )
    with pytest.raises(ValueError, match="超出允许范围"):
        run_funding_arbitrage_rolling_sensitivity(
            signals(), {"fee_rate": [0.02]}, window_size=2,
        )


def test_rolling_sensitivity_caps_parameter_combinations():
    with pytest.raises(ValueError, match="不能超过50"):
        run_funding_arbitrage_rolling_sensitivity(
            signals(),
            {
                "fee_rate": [0.0001, 0.0002, 0.0003, 0.0004, 0.0005, 0.0006, 0.0007, 0.0008],
                "slippage_rate": [0.0001, 0.0002, 0.0003, 0.0004, 0.0005, 0.0006, 0.0007, 0.0008],
            },
            window_size=2,
        )
