"""No-martingale and risk-reduction policy tests."""
import pytest
from backend.risk.position_change_guard import evaluate_risk_increase

def test_profitable_trend_add_allowed_only_without_risk_increase():
    r=evaluate_risk_increase(action="add_position",current_notional=100,proposed_notional=120,current_stop_risk=2,proposed_stop_risk=1.8,current_unrealized_net_pnl=5)
    assert r["allowed"] is True

@pytest.mark.parametrize("pnl",[0,-0.01])
def test_flat_or_losing_position_cannot_be_averaged_down(pnl):
    r=evaluate_risk_increase(action="add_position",current_notional=100,proposed_notional=110,current_stop_risk=2,proposed_stop_risk=1,current_unrealized_net_pnl=pnl)
    assert "martingale_averaging_down_forbidden" in r["breaches"]

def test_missing_profit_evidence_fails_closed():
    r=evaluate_risk_increase(action="add_position",current_notional=100,proposed_notional=110,current_stop_risk=2,proposed_stop_risk=1)
    assert "missing_position_profit_evidence" in r["breaches"]

def test_addition_cannot_increase_aggregate_stop_risk():
    r=evaluate_risk_increase(action="add_position",current_notional=100,proposed_notional=110,current_stop_risk=2,proposed_stop_risk=2.1,current_unrealized_net_pnl=5)
    assert "add_position_increases_stop_risk" in r["breaches"]

def test_post_loss_trade_risk_cannot_escalate():
    r=evaluate_risk_increase(action="new_trade",current_notional=0,proposed_notional=50,current_stop_risk=0,proposed_stop_risk=1,consecutive_losses=1,previous_trade_risk=1,proposed_trade_risk=1.2)
    assert "post_loss_risk_escalation_forbidden" in r["breaches"]

def test_three_consecutive_losses_do_not_block_a_reduced_risk_trade():
    r=evaluate_risk_increase(action="new_trade",current_notional=0,proposed_notional=20,current_stop_risk=0,proposed_stop_risk=0.5,consecutive_losses=3,previous_trade_risk=1,proposed_trade_risk=0.5)
    assert r["allowed"] is True
    assert "consecutive_loss_cooldown_required" not in r["breaches"]

def test_active_cooldown_blocks_new_entries_even_if_risk_is_reduced():
    r=evaluate_risk_increase(action="new_trade",current_notional=0,proposed_notional=20,current_stop_risk=0,proposed_stop_risk=0.2,risk_reduction_cooldown=True)
    assert "risk_reduction_cooldown_active" in r["breaches"]

def test_risk_reduction_action_cannot_increase_exposure():
    r=evaluate_risk_increase(action="reduce_position",current_notional=100,proposed_notional=110,current_stop_risk=2,proposed_stop_risk=1)
    assert "risk_reduction_cannot_increase_notional" in r["breaches"]

@pytest.mark.parametrize("kwargs",[{"current_notional":-1},{"proposed_stop_risk":float("nan")}])
def test_invalid_numeric_evidence_fails_closed(kwargs):
    args=dict(action="add_position",current_notional=10,proposed_notional=11,current_stop_risk=1,proposed_stop_risk=1,current_unrealized_net_pnl=1)
    args.update(kwargs)
    with pytest.raises(ValueError):
        evaluate_risk_increase(**args)


def test_configured_loss_threshold_overrides_default_cooldown_count():
    result = evaluate_risk_increase(
        action="new_trade", current_notional=0, proposed_notional=20,
        current_stop_risk=0, proposed_stop_risk=0.5,
        consecutive_losses=4, max_consecutive_losses=10,
        previous_trade_risk=1, proposed_trade_risk=0.5,
    )
    assert result["allowed"] is True
