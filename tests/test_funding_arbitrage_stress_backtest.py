import pytest

from backend.backtest.funding_arbitrage_stress import (
    run_funding_arbitrage_stress_backtest,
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


def run(signals, scenarios):
    return run_funding_arbitrage_stress_backtest(
        signals,
        scenarios,
        initial_balance=200,
        fee_rate=0.00002,
        slippage_rate=0.00001,
        max_notional_percent=0.5,
    )


def test_baseline_stress_scenario_matches_standard_backtest():
    result = run([signal()], [{"name": "baseline"}])

    assert result["status"] == "success"
    assert result["automatic_strategy_selection"] is False
    assert result["deployment_authorized"] is False
    assert result["baseline"]["final_balance"] == pytest.approx(200.0 + result["baseline"]["net_profit_usdt"])
    assert result["scenarios"][0]["final_balance"] == pytest.approx(
        result["baseline"]["final_balance"]
    )


def test_adverse_basis_shock_reduces_positive_funding_trade_result():
    result = run(
        [signal()],
        [{"name": "basis_widening", "basis_shock_bps": 100}],
    )

    stressed = result["scenarios"][0]
    assert stressed["final_balance"] < result["baseline"]["final_balance"]
    assert stressed["parameters"]["basis_shock_bps"] == 100


def test_slippage_expansion_reduces_final_balance():
    result = run(
        [signal()],
        [{"name": "slippage_4x", "slippage_multiplier": 4}],
    )

    assert result["scenarios"][0]["final_balance"] < result["baseline"]["final_balance"]
    assert result["scenarios"][0]["parameters"]["effective_slippage_rate"] == pytest.approx(
        0.00004
    )


def test_liquidity_cap_scales_executable_notional():
    result = run(
        [signal()],
        [{"name": "thin_book", "max_executable_notional_usdt": 40}],
    )

    stressed = result["scenarios"][0]
    assert stressed["closed_trades"] == 1
    assert stressed["liquidity_scaled_signals"][0]["executed_notional_usdt"] == 40
    assert stressed["final_balance"] < result["baseline"]["final_balance"]


def test_liquidity_exhaustion_rejects_signal_below_minimum_fill():
    result = run(
        [signal()],
        [{
            "name": "empty_book",
            "max_executable_notional_usdt": 2,
            "minimum_fill_notional_usdt": 5,
        }],
    )

    stressed = result["scenarios"][0]
    assert stressed["closed_trades"] == 0
    assert stressed["skipped_signals"] == 1
    assert len(stressed["liquidity_rejected_signals"]) == 1
    assert stressed["final_balance"] == 200


def test_one_leg_failure_records_unhedged_exposure_and_emergency_loss():
    result = run(
        [signal()],
        [{
            "name": "perpetual_leg_failure",
            "leg_failure_cases": [{
                "signal_index": 0,
                "failed_leg": "perpetual",
                "adverse_move_bps": 100,
            }],
        }],
    )

    stressed = result["scenarios"][0]
    assert stressed["closed_trades"] == 0
    assert len(stressed["leg_failure_events"]) == 1
    event = stressed["leg_failure_events"][0]
    assert event["filled_unhedged_leg"] == "spot"
    assert event["unhedged_notional_usdt"] == 80
    assert event["emergency_unwind_loss_usdt"] == pytest.approx(0.8048)
    assert event["recovery_simulated"] is False
    assert stressed["final_balance"] == pytest.approx(199.1952)


def test_stress_runner_rejects_duplicate_or_invalid_failure_cases():
    with pytest.raises(ValueError, match="重复"):
        run(
            [signal()],
            [{
                "name": "duplicate_failure",
                "leg_failure_cases": [
                    {
                        "signal_index": 0,
                        "failed_leg": "spot",
                        "adverse_move_bps": 50,
                    },
                    {
                        "signal_index": 0,
                        "failed_leg": "perpetual",
                        "adverse_move_bps": 50,
                    },
                ],
            }],
        )

    with pytest.raises(ValueError, match="failed_leg"):
        run(
            [signal()],
            [{
                "name": "invalid_leg",
                "leg_failure_cases": [{
                    "signal_index": 0,
                    "failed_leg": "both",
                    "adverse_move_bps": 50,
                }],
            }],
        )


def test_stress_runner_rejects_slippage_above_supported_ceiling():
    with pytest.raises(ValueError, match="滑点超过"):
        run_funding_arbitrage_stress_backtest(
            [signal()],
            [{"name": "extreme_slippage", "slippage_multiplier": 20}],
            initial_balance=200,
            fee_rate=0.00002,
            slippage_rate=0.002,
            max_notional_percent=0.5,
        )
