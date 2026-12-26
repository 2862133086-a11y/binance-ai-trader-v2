"""Hard policy checks for position increases; pure paper-risk logic only."""
from __future__ import annotations
import math

def _finite(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{field} must be a finite number")
    return result

def evaluate_risk_increase(*, action: str, current_notional: float,
    proposed_notional: float, current_stop_risk: float, proposed_stop_risk: float,
    current_unrealized_net_pnl: float | None = None, consecutive_losses: int = 0,
    max_consecutive_losses: int = 3,
    previous_trade_risk: float | None = None, proposed_trade_risk: float | None = None,
    risk_reduction_cooldown: bool = False) -> dict:
    """Reject averaging down, post-loss risk escalation and active cooldown entries."""
    if action not in {"add_position", "new_trade", "reduce_position"}:
        raise ValueError("action is invalid")
    current_notional = _finite(current_notional, "current_notional")
    proposed_notional = _finite(proposed_notional, "proposed_notional")
    current_stop_risk = _finite(current_stop_risk, "current_stop_risk")
    proposed_stop_risk = _finite(proposed_stop_risk, "proposed_stop_risk")
    if min(current_notional, proposed_notional, current_stop_risk, proposed_stop_risk) < 0:
        raise ValueError("notional and stop risk cannot be negative")
    if isinstance(consecutive_losses, bool) or not isinstance(consecutive_losses, int) or consecutive_losses < 0:
        raise ValueError("consecutive_losses must be a nonnegative integer")
    if isinstance(max_consecutive_losses, bool) or not isinstance(max_consecutive_losses, int) or max_consecutive_losses < 1:
        raise ValueError("max_consecutive_losses must be a positive integer")
    if not isinstance(risk_reduction_cooldown, bool):
        raise ValueError("risk_reduction_cooldown must be boolean")
    breaches = []
    if action == "add_position":
        if current_unrealized_net_pnl is None:
            breaches.append("missing_position_profit_evidence")
        elif _finite(current_unrealized_net_pnl, "current_unrealized_net_pnl") <= 0:
            breaches.append("martingale_averaging_down_forbidden")
        if proposed_notional <= current_notional:
            breaches.append("add_position_must_increase_notional")
        if proposed_stop_risk > current_stop_risk + 1e-9:
            breaches.append("add_position_increases_stop_risk")
    if action == "new_trade":
        if risk_reduction_cooldown:
            breaches.append("risk_reduction_cooldown_active")
        if consecutive_losses > 0:
            if previous_trade_risk is None or proposed_trade_risk is None:
                breaches.append("missing_post_loss_risk_evidence")
            else:
                previous = _finite(previous_trade_risk, "previous_trade_risk")
                proposed = _finite(proposed_trade_risk, "proposed_trade_risk")
                if previous < 0 or proposed < 0:
                    raise ValueError("trade risk cannot be negative")
                if proposed > previous + 1e-9:
                    breaches.append("post_loss_risk_escalation_forbidden")
            # Consecutive losses do not impose a fixed trade-count lockout.
            # Post-loss risk escalation remains forbidden until a profitable trade.
    if action == "reduce_position":
        if proposed_notional > current_notional + 1e-9:
            breaches.append("risk_reduction_cannot_increase_notional")
        if proposed_stop_risk > current_stop_risk + 1e-9:
            breaches.append("risk_reduction_cannot_increase_stop_risk")
    unique = sorted(set(breaches))
    return {"status": "allowed" if not unique else "blocked", "allowed": not unique,
        "breaches": unique, "martingale_policy": "forbidden",
        "order_submitted": False, "paper_only": True}
