"""单腿成交/故障注入风险演练计算器（仅模拟研究，不执行补腿或平仓）。"""
from __future__ import annotations

import math

MAX_CASES = 10_000


def _positive(value, name, *, allow_zero=False):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be finite")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be finite") from None
    if not math.isfinite(number) or (number < 0 if allow_zero else number <= 0):
        raise ValueError(f"{name} is out of range")
    return number


def run_single_leg_failure_drill(cases):
    """对每个模拟故障场景计算残留单腿方向、冲击损失和缓冲覆盖。

    case字段：pair_direction、failed_leg、surviving_leg_notional、
    adverse_shock_bps、fee_and_slippage_buffer、available_loss_buffer、
    max_unhedged_notional、market_data_fresh。
    """
    if not isinstance(cases, list) or not cases or len(cases) > MAX_CASES:
        raise ValueError("cases must be a non-empty bounded list")
    results = []
    for index, case in enumerate(cases):
        if not isinstance(case, dict):
            raise ValueError(f"case {index} must be an object")
        direction = case.get("pair_direction")
        if direction not in {"spot_long_perpetual_short", "spot_short_perpetual_long"}:
            raise ValueError(f"case {index} pair_direction is invalid")
        failed = case.get("failed_leg")
        if failed not in {"spot", "perpetual"}:
            raise ValueError(f"case {index} failed_leg is invalid")
        notional = _positive(case.get("surviving_leg_notional"), "surviving_leg_notional", allow_zero=True)
        shock = _positive(case.get("adverse_shock_bps"), "adverse_shock_bps")
        if shock > 10_000:
            raise ValueError("adverse_shock_bps cannot exceed 10000")
        costs = _positive(case.get("fee_and_slippage_buffer"), "fee_and_slippage_buffer", allow_zero=True)
        loss_buffer = _positive(case.get("available_loss_buffer"), "available_loss_buffer", allow_zero=True)
        max_notional = _positive(case.get("max_unhedged_notional"), "max_unhedged_notional")
        fresh = case.get("market_data_fresh")
        if not isinstance(fresh, bool):
            raise ValueError("market_data_fresh must be boolean")
        surviving_leg = "perpetual" if failed == "spot" else "spot"
        if direction == "spot_long_perpetual_short":
            surviving_side = "short" if surviving_leg == "perpetual" else "long"
        else:
            surviving_side = "long" if surviving_leg == "perpetual" else "short"
        stressed_pnl_loss = notional * shock / 10_000
        total_stressed_loss = stressed_pnl_loss + costs
        breaches = []
        if not fresh:
            breaches.append("market_data_stale_or_missing")
        if notional > max_notional:
            breaches.append("max_unhedged_notional_exceeded")
        if total_stressed_loss > loss_buffer:
            breaches.append("single_leg_loss_buffer_exceeded")
        if notional == 0:
            status = "no_residual_exposure"
        elif not fresh:
            status = "reconciliation_required"
        elif breaches:
            status = "risk_limit_breached"
        else:
            status = "within_drill_limits"
        results.append({
            "case_id": str(case.get("case_id", index + 1)),
            "failed_leg": failed,
            "surviving_leg": surviving_leg,
            "surviving_side": surviving_side,
            "surviving_leg_notional": round(notional, 8),
            "adverse_shock_bps": shock,
            "stressed_market_loss": round(stressed_pnl_loss, 8),
            "fee_and_slippage_buffer": round(costs, 8),
            "total_stressed_loss": round(total_stressed_loss, 8),
            "available_loss_buffer": round(loss_buffer, 8),
            "breaches": breaches,
            "status": status,
            "automatic_repair_or_order_submission": False,
        })
    return {
        "status": "success",
        "mode": "paper_only_single_leg_failure_drill",
        "case_count": len(results),
        "cases": results,
        "order_submission_enabled": False,
        "automatic_hedging_enabled": False,
        "trading_authorized": False,
        "warning": "这是静态压力演练，不模拟真实撮合、延迟、跳空路径或交易所保证金/强平；任何单腿异常均须暂停新开仓并进入人工/对账处理，不得由此自动补腿或追单。",
    }
