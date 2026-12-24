import pytest

from backend.risk.funding_arbitrage_margin import (
    estimate_funding_arbitrage_margin,
)


def position():
    return {
        "spot_side": "long",
        "perpetual_side": "short",
        "spot_quantity": 0.0008,
        "perpetual_quantity": 0.0008,
    }


def estimate(**overrides):
    args = {
        "spot_price": 100_000,
        "perpetual_price": 100_100,
        "account_equity_usdt": 200,
        "spot_collateral_rate": 1.0,
        "perpetual_initial_margin_rate": 0.10,
        "perpetual_maintenance_margin_rate": 0.005,
        "additional_buffer_rate": 0.10,
        "minimum_maintenance_coverage": 1.5,
    }
    args.update(overrides)
    return estimate_funding_arbitrage_margin(position(), **args)


def test_margin_estimator_reports_requirements_and_sufficient_equity():
    result = estimate()

    assert result["status"] == "success"
    assert result["decision"] == "MARGIN_OK"
    assert result["spot_collateral_required_usdt"] == pytest.approx(80)
    assert result["perpetual_initial_margin_required_usdt"] == pytest.approx(8.008)
    assert result["maintenance_margin_estimate_usdt"] == pytest.approx(0.4004)
    assert result["free_equity_after_requirements_usdt"] > 0
    assert result["inputs_are_external_assumptions"] is True


def test_margin_estimator_rejects_insufficient_initial_equity():
    result = estimate(account_equity_usdt=50)

    assert result["status"] == "success"
    assert result["decision"] == "INSUFFICIENT_INITIAL_MARGIN"
    assert result["free_equity_after_requirements_usdt"] < 0


def test_margin_estimator_flags_low_maintenance_coverage():
    result = estimate(
        account_equity_usdt=9,
        spot_collateral_rate=0.01,
        perpetual_initial_margin_rate=0.10,
        perpetual_maintenance_margin_rate=0.10,
        additional_buffer_rate=0,
        minimum_maintenance_coverage=1.5,
    )

    assert result["decision"] == "MAINTENANCE_BUFFER_LOW"
    assert result["free_equity_after_requirements_usdt"] > 0
    assert result["maintenance_coverage_ratio"] < 1.5


def test_margin_estimator_rejects_same_direction_legs():
    invalid = position()
    invalid["perpetual_side"] = "long"
    result = estimate_funding_arbitrage_margin(
        invalid,
        spot_price=100_000,
        perpetual_price=100_000,
        account_equity_usdt=200,
        spot_collateral_rate=1,
        perpetual_initial_margin_rate=0.1,
        perpetual_maintenance_margin_rate=0.005,
    )

    assert result["status"] == "rejected"
    assert "方向相同" in result["reason"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"account_equity_usdt": True},
        {"spot_price": float("nan")},
        {"spot_collateral_rate": 0},
        {"perpetual_initial_margin_rate": 0.01, "perpetual_maintenance_margin_rate": 0.02},
        {"perpetual_maintenance_margin_rate": 0},
        {"additional_buffer_rate": 1.1},
        {"minimum_maintenance_coverage": 101},
    ],
)
def test_margin_estimator_rejects_invalid_assumptions(overrides):
    result = estimate(**overrides)
    assert result["status"] == "rejected"



def test_margin_estimator_rejects_unrepresentable_integer_assumptions():
    result = estimate(account_equity_usdt=10 ** 1000)

    assert result["status"] == "rejected"
    assert "无效数字" in result["reason"]


def test_margin_estimator_rejects_intermediate_collateral_overflow():
    oversized_position = {
        "spot_side": "long",
        "perpetual_side": "short",
        "spot_quantity": 5e307,
        "perpetual_quantity": 5e307,
    }
    result = estimate_funding_arbitrage_margin(
        oversized_position,
        spot_price=1,
        perpetual_price=1,
        account_equity_usdt=1e308,
        spot_collateral_rate=5,
        perpetual_initial_margin_rate=0.1,
        perpetual_maintenance_margin_rate=0.005,
        additional_buffer_rate=0,
    )

    assert result["status"] == "rejected"
    assert "溢出" in result["reason"]
