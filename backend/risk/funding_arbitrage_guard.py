"""资金费率套利持仓风险监控。

该模块只计算风险状态，不发送订单。行情失效时要求暂停并刷新，
不得用陈旧报价伪造紧急平仓价格。
"""

import math


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _positive(value):
    return _finite(value) and value > 0


def assess_funding_arbitrage_risk(
    position,
    *,
    spot_price,
    perpetual_price,
    timestamp_ms,
    spot_data_timestamp_ms,
    perpetual_data_timestamp_ms,
    margin_equity_usdt,
    maintenance_margin_usdt,
    max_basis_deviation_rate=0.01,
    max_leg_notional_mismatch_rate=0.02,
    max_holding_hours=72,
    max_data_age_ms=30_000,
    max_loss_usdt=None,
    estimated_close_fee_rate=0.001,
    estimated_close_slippage_rate=0.0005,
):
    """评估套利仓位基差、腿间偏离、保证金、持有时长和未实现损益。

    返回 HOLD（正常监控）、PAUSE_AND_REFRESH（行情不可用）或
    EXIT_REQUIRED（风险阈值触发）。EXIT_REQUIRED 仍需由上层模拟执行器
    以两腿有效报价原子平仓；本函数绝不提交订单。
    """
    if not isinstance(position, dict):
        return {"status": "invalid", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["持仓数据格式无效"]}

    numeric = {
        "spot_price": spot_price,
        "perpetual_price": perpetual_price,
        "margin_equity_usdt": margin_equity_usdt,
        "maintenance_margin_usdt": maintenance_margin_usdt,
        "max_basis_deviation_rate": max_basis_deviation_rate,
        "max_leg_notional_mismatch_rate": max_leg_notional_mismatch_rate,
        "max_holding_hours": max_holding_hours,
        "estimated_close_fee_rate": estimated_close_fee_rate,
        "estimated_close_slippage_rate": estimated_close_slippage_rate,
    }
    if max_loss_usdt is not None:
        numeric["max_loss_usdt"] = max_loss_usdt
    if not all(_finite(v) for v in numeric.values()):
        return {"status": "invalid", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["风险参数包含无效数字、布尔值或非有限数值"]}
    if not _positive(spot_price) or not _positive(perpetual_price):
        return {"status": "invalid", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["现货或永续价格无效"]}
    if not _positive(maintenance_margin_usdt):
        return {"status": "invalid", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["维持保证金必须为正数"]}
    # 保证金权益允许为零或负数：在行情新鲜且有效时应触发退出，
    # 而不是把最危险的账户状态误判为普通输入错误。
    if not 0 < max_basis_deviation_rate <= 0.5:
        return {"status": "invalid", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["基差偏离阈值无效"]}
    if not 0 < max_leg_notional_mismatch_rate <= 0.5:
        return {"status": "invalid", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["双腿名义金额偏差阈值无效"]}
    if not 0 <= estimated_close_fee_rate <= 0.01:
        return {"status": "invalid", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["预计平仓手续费率无效"]}
    if not 0 <= estimated_close_slippage_rate <= 0.02:
        return {"status": "invalid", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["预计平仓滑点率无效"]}
    if max_holding_hours <= 0 or max_holding_hours > 24 * 365:
        return {"status": "invalid", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["最大持有时间无效"]}
    if isinstance(max_data_age_ms, bool) or not isinstance(max_data_age_ms, int) or max_data_age_ms <= 0:
        return {"status": "invalid", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["行情最大允许延迟无效"]}
    if max_loss_usdt is not None and max_loss_usdt <= 0:
        return {"status": "invalid", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["最大亏损阈值必须为正数"]}

    timestamps = (timestamp_ms, spot_data_timestamp_ms, perpetual_data_timestamp_ms)
    if any(isinstance(v, bool) or not isinstance(v, int) or v <= 0 for v in timestamps):
        return {"status": "invalid", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["行情时间戳无效"]}
    if (spot_data_timestamp_ms > timestamp_ms
            or perpetual_data_timestamp_ms > timestamp_ms
            or timestamp_ms - spot_data_timestamp_ms > max_data_age_ms
            or timestamp_ms - perpetual_data_timestamp_ms > max_data_age_ms):
        return {"status": "stale", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["现货或永续行情过期/位于未来，禁止用旧价格评估退出"]}

    required = (
        "spot_side", "perpetual_side", "spot_quantity",
        "perpetual_quantity", "spot_entry_price", "perpetual_entry_price",
        "opened_at_ms",
    )
    if any(key not in position for key in required):
        return {"status": "invalid", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["持仓缺少风险计算所需字段"]}
    if position["spot_side"] not in ("long", "short") or position["perpetual_side"] not in ("long", "short"):
        return {"status": "invalid", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["持仓方向无效"]}
    if position["spot_side"] == position["perpetual_side"]:
        return {"status": "invalid", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["套利两腿必须方向相反，拒绝方向性裸露仓位"]}
    values = [position[k] for k in (
        "spot_quantity", "perpetual_quantity",
        "spot_entry_price", "perpetual_entry_price",
    )]
    if not all(_positive(v) for v in values):
        return {"status": "invalid", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["持仓数量或开仓价格无效"]}
    opened_at = position["opened_at_ms"]
    if isinstance(opened_at, bool) or not isinstance(opened_at, int) or opened_at <= 0 or opened_at > timestamp_ms:
        return {"status": "invalid", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["开仓时间戳无效或晚于当前时间"]}

    spot_notional = position["spot_quantity"] * spot_price
    perp_notional = position["perpetual_quantity"] * perpetual_price
    total_notional = max(spot_notional, perp_notional)
    mismatch = abs(spot_notional - perp_notional) / total_notional
    entry_basis = (position["perpetual_entry_price"] - position["spot_entry_price"]) / position["spot_entry_price"]
    current_basis = (perpetual_price - spot_price) / spot_price
    basis_deviation = abs(current_basis - entry_basis)

    spot_sign = 1 if position["spot_side"] == "long" else -1
    perp_sign = 1 if position["perpetual_side"] == "long" else -1
    spot_pnl = (spot_price - position["spot_entry_price"]) * position["spot_quantity"] * spot_sign
    perp_pnl = (perpetual_price - position["perpetual_entry_price"]) * position["perpetual_quantity"] * perp_sign
    funding = position.get("funding_income_usdt", 0.0)
    opening_fees = position.get("opening_fees_usdt", 0.0)
    borrow_cost = position.get("borrow_cost_usdt", 0.0)
    if (
        not all(_finite(v) for v in (funding, opening_fees, borrow_cost))
        or opening_fees < 0
        or borrow_cost < 0
    ):
        return {"status": "invalid", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["持仓累计资金费或成本字段无效"]}
    estimated_close_cost = (spot_notional + perp_notional) * (
        estimated_close_fee_rate + estimated_close_slippage_rate
    )
    unrealized_net = (
        spot_pnl + perp_pnl + funding - opening_fees - borrow_cost
        - estimated_close_cost
    )
    holding_hours = (timestamp_ms - opened_at) / 3_600_000
    margin_coverage = margin_equity_usdt / maintenance_margin_usdt

    reasons = []
    if basis_deviation > max_basis_deviation_rate:
        reasons.append("现货与永续基差偏离超过阈值")
    if mismatch > max_leg_notional_mismatch_rate:
        reasons.append("双腿当前名义金额失衡")
    if margin_coverage <= 1.2:
        reasons.append("保证金权益接近维持保证金，覆盖倍数不高于1.2")
    if holding_hours > max_holding_hours:
        reasons.append("持仓时间超过策略上限")
    if max_loss_usdt is not None and unrealized_net <= -max_loss_usdt:
        reasons.append("套利组合净亏损达到最大亏损阈值")

    metrics = {
        "spot_notional_usdt": round(spot_notional, 8),
        "perpetual_notional_usdt": round(perp_notional, 8),
        "leg_mismatch_rate": round(mismatch, 8),
        "entry_basis_rate": round(entry_basis, 8),
        "current_basis_rate": round(current_basis, 8),
        "basis_deviation_rate": round(basis_deviation, 8),
        "estimated_close_cost_usdt": round(estimated_close_cost, 8),
        "unrealized_net_pnl_usdt": round(unrealized_net, 8),
        "margin_coverage_ratio": round(margin_coverage, 8),
        "holding_hours": round(holding_hours, 8),
    }
    if not all(math.isfinite(v) for v in metrics.values()):
        return {"status": "invalid", "decision": "PAUSE_AND_REFRESH",
                "reasons": ["风险指标计算溢出"]}
    return {
        "status": "risk_triggered" if reasons else "ok",
        "decision": "EXIT_REQUIRED" if reasons else "HOLD",
        "reasons": reasons,
        "metrics": metrics,
        "mode": "paper_risk_monitor_only",
        "warning": "EXIT_REQUIRED 仅是风险告警；必须取得两腿新鲜有效报价后由模拟执行器处理，不会自动下单。",
    }
