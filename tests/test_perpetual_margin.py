import pytest

from backend.risk.perpetual_margin import calculate_isolated_liquidation


def one_tier():
    return [{
        "max_notional": None,
        "initial_margin_rate": 0.10,
        "maintenance_margin_rate": 0.005,
        "maintenance_amount": 0,
    }]


def calculate(**overrides):
    args = {
        "side": "long",
        "quantity": 1,
        "entry_price": 100,
        "mark_price": 100,
        "isolated_margin": 20,
        "tiers": one_tier(),
        "liquidation_fee_rate": 0.0005,
        "tier_source": "test fixture only",
        "as_of_ms": 1_800_000_000_000,
    }
    args.update(overrides)
    return calculate_isolated_liquidation(**args)


def test_long_liquidation_price_uses_maintenance_and_fee_buffer():
    result = calculate()

    assert result["status"] == "success"
    assert result["initial_margin_required_usdt"] == pytest.approx(10)
    assert result["maintenance_margin_estimate_usdt"] == pytest.approx(0.5)
    assert result["liquidation_fee_buffer_usdt"] == pytest.approx(0.05)
    assert result["liquidation_price"] == pytest.approx(80.4424778761)
    assert result["liquidation_price"] < 100
    assert result["tier_source"] == "test fixture only"
    assert result["inputs_are_external_assumptions"] is True


def test_short_liquidation_price_uses_short_formula():
    result = calculate(side="short")

    assert result["status"] == "success"
    assert result["liquidation_price"] == pytest.approx(119.3436101442)
    assert result["liquidation_price"] > 100


def test_tier_schedule_is_used_at_candidate_liquidation_not_only_entry():
    tiers = [
        {
            "max_notional": 10_000,
            "initial_margin_rate": 0.10,
            "maintenance_margin_rate": 0.005,
            "maintenance_amount": 0,
        },
        {
            "max_notional": None,
            "initial_margin_rate": 0.20,
            "maintenance_margin_rate": 0.01,
            "maintenance_amount": 50,
        },
    ]
    result = calculate(
        side="short",
        quantity=1,
        entry_price=10_000,
        mark_price=10_000,
        isolated_margin=2_000,
        tiers=tiers,
        liquidation_fee_rate=0,
    )

    assert result["status"] == "success"
    assert result["liquidation_tier"]["maintenance_margin_rate"] == 0.01
    assert result["liquidation_price"] == pytest.approx(11_930.6930693069)
    assert result["liquidation_price"] > 10_000


@pytest.mark.parametrize(
    "overrides",
    [
        {"side": "buy"},
        {"quantity": 0},
        {"entry_price": float("inf")},
        {"isolated_margin": 0},
        {"liquidation_fee_rate": 1},
        {"tier_source": ""},
        {"as_of_ms": True},
        {"tiers": []},
        {"tiers": [{"max_notional": None, "initial_margin_rate": 0.01, "maintenance_margin_rate": 0.02}]},
        {"tiers": [{"max_notional": 100, "initial_margin_rate": 0.1, "maintenance_margin_rate": 0.005}]},
    ],
)
def test_invalid_margin_inputs_fail_closed(overrides):
    assert calculate(**overrides)["status"] == "rejected"


def test_rejects_margin_below_initial_requirement():
    result = calculate(isolated_margin=9.99)

    assert result["status"] == "rejected"
    assert "初始保证金" in result["reason"]


def test_rejects_insufficient_buffer_when_liquidation_price_crosses_entry():
    stressed_tier = [{
        "max_notional": None,
        "initial_margin_rate": 0.10,
        "maintenance_margin_rate": 0.09,
        "maintenance_amount": 0,
    }]
    result = calculate(
        isolated_margin=10,
        tiers=stressed_tier,
        liquidation_fee_rate=0.02,
    )

    assert result["status"] == "rejected"


def test_rejects_unrepresentable_intermediate_values():
    result = calculate(
        quantity=1e308,
        entry_price=1e308,
        isolated_margin=1e308,
    )

    assert result["status"] == "rejected"


def test_rejects_discontinuous_maintenance_tier_schedule():
    discontinuous = [
        {
            "max_notional": 10_000,
            "initial_margin_rate": 0.10,
            "maintenance_margin_rate": 0.005,
            "maintenance_amount": 0,
        },
        {
            "max_notional": None,
            "initial_margin_rate": 0.20,
            "maintenance_margin_rate": 0.01,
            "maintenance_amount": 20,
        },
    ]
    result = calculate(
        side="short",
        entry_price=10_000,
        mark_price=10_000,
        tiers=discontinuous,
    )

    assert result["status"] == "rejected"
    assert "不连续" in result["reason"]


def test_mark_price_updates_unrealized_equity_and_liquidation_status():
    safe = calculate(mark_price=90)
    breached = calculate(mark_price=80)

    assert safe["status"] == "success"
    assert safe["current_unrealized_pnl_usdt"] == pytest.approx(-10)
    assert safe["current_equity_usdt"] == pytest.approx(10)
    assert safe["liquidation_threshold_breached"] is False

    assert breached["status"] == "success"
    assert breached["current_equity_usdt"] == pytest.approx(0)
    assert breached["liquidation_threshold_breached"] is True


def test_short_mark_price_uses_short_unrealized_pnl_sign():
    result = calculate(side="short", mark_price=120)

    assert result["current_unrealized_pnl_usdt"] == pytest.approx(-20)
    assert result["current_equity_usdt"] == pytest.approx(0)
    assert result["liquidation_threshold_breached"] is True
