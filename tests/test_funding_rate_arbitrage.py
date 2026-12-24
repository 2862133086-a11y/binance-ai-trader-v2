import time

import pytest

from backend.strategy.funding_rate_arbitrage import (
    evaluate_funding_arbitrage,
)


def make_args(**overrides):
    now = int(time.time() * 1000)
    args = {
        "symbol": "BTCUSDT",
        "spot_price": 100_000,
        "perpetual_mark_price": 100_050,
        "predicted_funding_rate": 0.001,
        "funding_interval_hours": 8,
        "next_funding_time_ms": now + 60 * 60 * 1000,
        "data_timestamp_ms": now,
        "now_ms": now,
        "holding_period_hours": 8,
        "notional_usdt": 100,
        "fee_rate": 0.00002,
        "slippage_rate": 0.00001,
        "basis_risk_buffer_rate": 0.0001,
        "funding_haircut": 0.5,
        "spot_borrow_rate_per_hour": 0.00001,
    }
    args.update(overrides)
    return args


def test_positive_funding_selects_spot_long_perpetual_short():
    result = evaluate_funding_arbitrage(**make_args())

    assert result["status"] == "eligible"
    assert result["direction"] == "spot_long_perpetual_short"
    assert result["spot_side"] == "long"
    assert result["perpetual_side"] == "short"
    assert result["funding_events"] == 1
    assert result["spot_notional_usdt"] == result["perpetual_notional_usdt"]
    assert result["expected_net_profit_usdt"] > 0


def test_negative_funding_selects_spot_short_perpetual_long():
    result = evaluate_funding_arbitrage(
        **make_args(predicted_funding_rate=-0.001, spot_borrow_available=True)
    )

    assert result["status"] == "eligible"
    assert result["direction"] == "spot_short_perpetual_long"
    assert result["spot_side"] == "short"
    assert result["perpetual_side"] == "long"
    assert result["spot_borrow_cost_usdt"] > 0


def test_multiple_settlement_events_require_per_event_forecasts():
    args = make_args(
        next_funding_time_ms=int(time.time() * 1000) + 60 * 60 * 1000,
        holding_period_hours=18,
    )
    result = evaluate_funding_arbitrage(**args)

    assert result["status"] == "hold"
    assert result["decision"] == "HOLD"
    assert "每次结算对应" in result["reason"]


def test_no_funding_event_means_hold():
    result = evaluate_funding_arbitrage(
        **make_args(holding_period_hours=0.5)
    )

    assert result["status"] == "hold"
    assert result["decision"] == "HOLD"


@pytest.mark.parametrize(
    "overrides",
    [
        {"data_timestamp_ms": int(time.time() * 1000) - 60_000},
        {"next_funding_time_ms": int(time.time() * 1000) - 1},
        {"predicted_funding_rate": True},
        {"spot_price": float("nan")},
        {"fee_rate": -0.1},
        {"slippage_rate": 0.03},
        {"funding_interval_hours": 0},
        {"funding_haircut": 0},
        {"notional_usdt": 0},
        {"now_ms": True},
    ],
)
def test_invalid_or_stale_inputs_fail_closed(overrides):
    result = evaluate_funding_arbitrage(**make_args(**overrides))

    assert result["status"] == "hold"
    assert result["decision"] == "HOLD"


def test_historical_or_zero_funding_does_not_create_candidate():
    result = evaluate_funding_arbitrage(
        **make_args(predicted_funding_rate=0)
    )

    assert result["status"] == "hold"


def test_high_cost_opportunity_is_rejected_after_all_costs():
    result = evaluate_funding_arbitrage(
        **make_args(
            predicted_funding_rate=0.0001,
            fee_rate=0.001,
            slippage_rate=0.001,
            basis_risk_buffer_rate=0.001,
        )
    )

    assert result["status"] == "hold"
    assert result["expected_net_profit_usdt"] < 0


def test_result_is_simulation_only_and_warns_about_unmodeled_risks():
    result = evaluate_funding_arbitrage(**make_args())

    assert result["decision"] == "SIMULATED_CANDIDATE"
    assert "不代表可执行订单" in result["warning"]



def test_negative_funding_without_confirmed_borrow_is_rejected():
    result = evaluate_funding_arbitrage(
        **make_args(predicted_funding_rate=-0.001)
    )

    assert result["status"] == "hold"
    assert "借币可用" in result["reason"]

def test_single_settlement_forecast_is_not_extrapolated_to_later_events():
    args = make_args(
        funding_interval_hours=4,
        holding_period_hours=8,
        next_funding_time_ms=int(time.time() * 1000) + 60 * 60 * 1000,
    )
    result = evaluate_funding_arbitrage(**args)
    assert result["decision"] == "HOLD"
    assert "必须提供每次结算" in result["reason"]

def test_multi_settlement_requires_and_uses_each_asof_forecast():
    now = int(time.time() * 1000)
    next_time = now + 60 * 60 * 1000
    schedule = [
        {
            "funding_time_ms": next_time,
            "predicted_funding_rate": 0.001,
            "forecast_timestamp_ms": now,
            "source": "model-v1",
        },
        {
            "funding_time_ms": next_time + 8 * 60 * 60 * 1000,
            "predicted_funding_rate": 0.0008,
            "forecast_timestamp_ms": now,
            "source": "model-v1",
        },
        {
            "funding_time_ms": next_time + 16 * 60 * 60 * 1000,
            "predicted_funding_rate": 0.0006,
            "forecast_timestamp_ms": now,
            "source": "model-v1",
        },
    ]
    result = evaluate_funding_arbitrage(**make_args(
        next_funding_time_ms=next_time,
        holding_period_hours=18,
        now_ms=now,
        data_timestamp_ms=now,
        predicted_funding_events=schedule,
    ))

    assert result["decision"] == "SIMULATED_CANDIDATE"
    assert result["funding_events"] == 3
    assert result["gross_funding_income_usdt"] == pytest.approx(100 * (0.001 + 0.0008 + 0.0006))
    assert len(result["predicted_funding_events"]) == 3


def test_multi_settlement_forecast_schedule_rejects_wrong_time_or_future_snapshot():
    now = int(time.time() * 1000)
    next_time = now + 60 * 60 * 1000
    schedule = [
        {
            "funding_time_ms": next_time,
            "predicted_funding_rate": 0.001,
            "forecast_timestamp_ms": now,
            "source": "model-v1",
        },
        {
            "funding_time_ms": next_time + 8 * 60 * 60 * 1000 + 1,
            "predicted_funding_rate": 0.0008,
            "forecast_timestamp_ms": now,
            "source": "model-v1",
        },
        {
            "funding_time_ms": next_time + 16 * 60 * 60 * 1000,
            "predicted_funding_rate": 0.0006,
            "forecast_timestamp_ms": now,
            "source": "model-v1",
        },
    ]
    wrong_time = evaluate_funding_arbitrage(**make_args(
        next_funding_time_ms=next_time,
        holding_period_hours=18,
        predicted_funding_events=schedule,
    ))
    future_snapshot = evaluate_funding_arbitrage(**make_args(
        next_funding_time_ms=next_time,
        holding_period_hours=18,
        now_ms=now,
        data_timestamp_ms=now,
        predicted_funding_events=[
            {**item, "funding_time_ms": (
                item["funding_time_ms"] - 1
                if index == 1 else item["funding_time_ms"]
            ), "forecast_timestamp_ms": now + 1}
            for index, item in enumerate(schedule)
        ],
    ))
    assert wrong_time["decision"] == "HOLD"
    assert future_snapshot["decision"] == "HOLD"


def test_multi_settlement_forecast_direction_flip_is_rejected():
    now = int(time.time() * 1000)
    next_time = now + 60 * 60 * 1000
    schedule = [
        {
            "funding_time_ms": next_time,
            "predicted_funding_rate": 0.001,
            "forecast_timestamp_ms": now,
            "source": "model-v1",
        },
        {
            "funding_time_ms": next_time + 8 * 60 * 60 * 1000,
            "predicted_funding_rate": -0.0008,
            "forecast_timestamp_ms": now,
            "source": "model-v1",
        },
        {
            "funding_time_ms": next_time + 16 * 60 * 60 * 1000,
            "predicted_funding_rate": 0.0006,
            "forecast_timestamp_ms": now,
            "source": "model-v1",
        },
    ]
    result = evaluate_funding_arbitrage(**make_args(
        next_funding_time_ms=next_time,
        holding_period_hours=18,
        predicted_funding_events=schedule,
        data_timestamp_ms=now,
        now_ms=now,
    ))
    assert result["decision"] == "HOLD"
    assert "方向发生变化" in result["reason"]

def test_settlement_exactly_at_planned_exit_is_not_counted():
    now = int(time.time() * 1000)
    result = evaluate_funding_arbitrage(**make_args(
        next_funding_time_ms=now + 60 * 60 * 1000,
        holding_period_hours=1,
        now_ms=now,
        data_timestamp_ms=now,
    ))
    assert result["decision"] == "HOLD"
    assert "没有资金费结算" in result["reason"]

