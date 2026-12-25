"""No-martingale and risk-reduction policy tests."""
import pytest

from backend.risk.position_change_guard import evaluate_risk_increase


def test_profitable_trend_add_allowed_only_without_risk_increase():
    result = evaluate_risk_increase(
        action="add_position", current_notional=100, proposed_notional=120,
        current_stop_risk=2, proposed_stop_risk=1.8,
        current_unrealized_net_pnl=5,
    )
    assert result["allowed"] is True


@pytest.mark.parametrize("pnl", [0, -0.01])
def test_flat_or_losing_position_cannot_be_averaged_down(pnl):
    result = evaluate_risk_increase(
        action="add_position", current_notional=100, proposed_notional=110,
        current_stop_risk=2, proposed_stop_risk=1,
        current_unrealized_net_pnl=pnl,
    )
    assert "martingale_averaging_down_forbidden" in result["breaches"]


def test_missing_profit_evidence_fails_closed():
    result = evaluate_risk_increase(
        action="add_position", current_notional=100, proposed_notional=110,
        current_stop_risk=2, proposed_stop_risk=1,
    )
    assert "missing_position_profit_evidence" in result["breaches"]


def test_addition_cannot_increase_aggregate_stop_risk():
    result = evaluate_risk_increase(
        action="add_position", current_notional=100, proposed_notional=110,
        current_stop_risk=2, proposed_stop_risk=2.1,
        current_unrealized_net_pnl=5,
    )
    assert "add_position_increases_stop_risk" in result["breaches"]


def test_post_loss_trade_risk_cannot_escalate():
    result = evaluate_risk_increase(
        action="new_trade", current_notional=0, proposed_notional=50,
        current_stop_risk=0, proposed_stop_risk=1,
        consecutive_losses=1, previous_trade_risk=1,
        proposed_trade_risk=1.2,
    )
    assert "post_loss_risk_escalation_forbidden" in result["breaches"]


def test_three_consecutive_losses_require_cooldown():
    result = evaluate_risk_increase(
        action="new_trade", current_notional=0, proposed_notional=20,
        current_stop_risk=0, proposed_stop_risk=0.5,
        consecutive_losses=3, previous_trade_risk=1,
        proposed_trade_risk=0.5,
    )
    assert "consecutive_loss_cooldown_required" in result["breaches"]


def test_risk_reduction_action_cannot_increase_exposure():
    result = evaluate_risk_increase(
        action="reduce_position", current_notional=100, proposed_notional=110,
        current_stop_risk=2, proposed_stop_risk=1,
    )
    assert "risk_reduction_cannot_increase_notional" in result["breaches"]


@pytest.mark.parametrize("kwargs", [
    {"current_notional": -1},
    {"proposed_stop_risk": float("nan")},
])
def test_invalid_numeric_evidence_fails_closed(kwargs):
    args = dict(
        action="add_position", current_notional=10, proposed_notional=11,
        current_stop_risk=1, proposed_stop_risk=1,
        current_unrealized_net_pnl=1,
    )
    args.update(kwargs)
    with pytest.raises(ValueError):
        evaluate_risk_increase(**args)
