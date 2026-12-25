import pytest

from backend.backtest.single_leg_failure_drill import run_single_leg_failure_drill


def _case(**overrides):
    value = {
        "case_id": "spot-leg-failure",
        "pair_direction": "spot_long_perpetual_short",
        "failed_leg": "spot",
        "surviving_leg_notional": 80,
        "adverse_shock_bps": 300,
        "fee_and_slippage_buffer": 0.4,
        "available_loss_buffer": 5,
        "max_unhedged_notional": 100,
        "market_data_fresh": True,
    }
    value.update(overrides)
    return value


def test_single_leg_drill_maps_surviving_direction_and_stress_loss():
    result = run_single_leg_failure_drill([_case()])
    row = result["cases"][0]
    assert row["surviving_leg"] == "perpetual"
    assert row["surviving_side"] == "short"
    assert row["stressed_market_loss"] == pytest.approx(2.4)
    assert row["total_stressed_loss"] == pytest.approx(2.8)
    assert row["status"] == "within_drill_limits"
    assert result["automatic_hedging_enabled"] is False


def test_reverse_pair_direction_and_other_leg_failure():
    row = run_single_leg_failure_drill([_case(
        pair_direction="spot_short_perpetual_long", failed_leg="perpetual",
    )])["cases"][0]
    assert row["surviving_leg"] == "spot"
    assert row["surviving_side"] == "short"


def test_single_leg_drill_fails_closed_for_stale_market_and_risk_breaches():
    rows = run_single_leg_failure_drill([
        _case(market_data_fresh=False),
        _case(surviving_leg_notional=120),
        _case(available_loss_buffer=1),
    ])["cases"]
    assert rows[0]["status"] == "reconciliation_required"
    assert "market_data_stale_or_missing" in rows[0]["breaches"]
    assert rows[1]["status"] == "risk_limit_breached"
    assert rows[2]["status"] == "risk_limit_breached"
    assert all(row["automatic_repair_or_order_submission"] is False for row in rows)


def test_zero_residual_exposure_is_reported_without_false_alarm():
    row = run_single_leg_failure_drill([_case(surviving_leg_notional=0)])["cases"][0]
    assert row["status"] == "no_residual_exposure"


@pytest.mark.parametrize("changes", [
    {"pair_direction": "unknown"}, {"failed_leg": "both"},
    {"surviving_leg_notional": -1}, {"adverse_shock_bps": 10001},
    {"fee_and_slippage_buffer": float("nan")},
    {"available_loss_buffer": -1}, {"market_data_fresh": "yes"},
])
def test_invalid_single_leg_drill_inputs_are_rejected(changes):
    case = _case()
    case.update(changes)
    with pytest.raises(ValueError):
        run_single_leg_failure_drill([case])
