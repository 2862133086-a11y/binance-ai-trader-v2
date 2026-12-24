import pytest

from backend.risk.funding_arbitrage_guard import assess_funding_arbitrage_risk


NOW = 10_000_000


def position(**overrides):
    value = {
        "spot_side": "long",
        "perpetual_side": "short",
        "spot_quantity": 0.001,
        "perpetual_quantity": 0.001,
        "spot_entry_price": 100_000.0,
        "perpetual_entry_price": 100_010.0,
        "opened_at_ms": NOW - 3_600_000,
        "funding_income_usdt": 0.2,
        "opening_fees_usdt": 0.04,
        "borrow_cost_usdt": 0.0,
    }
    value.update(overrides)
    return value


def assess(pos=None, **overrides):
    args = {
        "spot_price": 100_000.0,
        "perpetual_price": 100_010.0,
        "timestamp_ms": NOW,
        "spot_data_timestamp_ms": NOW - 1000,
        "perpetual_data_timestamp_ms": NOW - 1000,
        "margin_equity_usdt": 20.0,
        "maintenance_margin_usdt": 5.0,
    }
    args.update(overrides)
    return assess_funding_arbitrage_risk(pos or position(), **args)


def test_healthy_hedged_position_returns_hold():
    result = assess()
    assert result["status"] == "ok"
    assert result["decision"] == "HOLD"
    assert result["metrics"]["margin_coverage_ratio"] == 4


def test_basis_deviation_requires_exit():
    result = assess(perpetual_price=102_000)
    assert result["decision"] == "EXIT_REQUIRED"
    assert any("基差" in reason for reason in result["reasons"])


def test_leg_notional_imbalance_requires_exit():
    pos = position(perpetual_quantity=0.0015)
    result = assess(pos)
    assert result["decision"] == "EXIT_REQUIRED"
    assert any("失衡" in reason for reason in result["reasons"])


def test_low_margin_coverage_requires_exit():
    result = assess(margin_equity_usdt=6.0, maintenance_margin_usdt=5.0)
    assert result["decision"] == "EXIT_REQUIRED"
    assert result["metrics"]["margin_coverage_ratio"] == 1.2


def test_maximum_holding_time_requires_exit():
    result = assess(max_holding_hours=0.5)
    assert result["decision"] == "EXIT_REQUIRED"
    assert any("持仓时间" in reason for reason in result["reasons"])


def test_maximum_loss_requires_exit():
    losing_position = position(funding_income_usdt=0.0, opening_fees_usdt=0.1)
    result = assess(losing_position, max_loss_usdt=0.01)
    assert result["decision"] == "EXIT_REQUIRED"
    assert any("最大亏损" in reason for reason in result["reasons"])


def test_stale_or_future_market_data_pauses_instead_of_using_old_quote():
    stale = assess(spot_data_timestamp_ms=NOW - 31_000)
    future = assess(perpetual_data_timestamp_ms=NOW + 1)
    assert stale["decision"] == "PAUSE_AND_REFRESH"
    assert future["decision"] == "PAUSE_AND_REFRESH"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"spot_price": float("nan")},
        {"perpetual_price": 0},
        {"timestamp_ms": True},
        {"spot_data_timestamp_ms": NOW + 1},
        {"margin_equity_usdt": float("inf")},
        {"maintenance_margin_usdt": 0},
        {"max_basis_deviation_rate": 0},
        {"max_leg_notional_mismatch_rate": 1},
        {"max_holding_hours": -1},
        {"max_data_age_ms": True},
        {"max_loss_usdt": 0},
        {"estimated_close_fee_rate": -0.1},
        {"estimated_close_slippage_rate": 0.1},
    ],
)
def test_invalid_risk_inputs_fail_closed(kwargs):
    result = assess(**kwargs)
    assert result["decision"] == "PAUSE_AND_REFRESH"


def test_invalid_position_fails_closed():
    assert assess({"spot_side": "long"})["decision"] == "PAUSE_AND_REFRESH"


def test_short_spot_and_long_perpetual_direction_is_supported():
    pos = position(spot_side="short", perpetual_side="long")
    result = assess(pos)
    assert result["decision"] == "HOLD"
    assert result["metrics"]["unrealized_net_pnl_usdt"] == pytest.approx(
        0.16 - 200.01 * (0.001 + 0.0005)
    )

def test_same_direction_legs_are_rejected_as_unhedged():
    pos = position(spot_side="long", perpetual_side="long")
    result = assess(pos)
    assert result["decision"] == "PAUSE_AND_REFRESH"
    assert any("方向相反" in reason for reason in result["reasons"])



@pytest.mark.parametrize("equity, expected_coverage", [(0.0, 0.0), (-2.0, -0.4)])
def test_non_positive_margin_equity_requires_exit_when_quotes_are_fresh(
    equity,
    expected_coverage,
):
    result = assess(margin_equity_usdt=equity, maintenance_margin_usdt=5.0)

    assert result["decision"] == "EXIT_REQUIRED"
    assert result["metrics"]["margin_coverage_ratio"] == pytest.approx(
        expected_coverage
    )
    assert any("保证金权益" in reason for reason in result["reasons"])


def test_non_positive_margin_equity_with_stale_quotes_still_pauses():
    result = assess(
        margin_equity_usdt=-2.0,
        maintenance_margin_usdt=5.0,
        spot_data_timestamp_ms=NOW - 31_000,
    )

    assert result["decision"] == "PAUSE_AND_REFRESH"
    assert "metrics" not in result
