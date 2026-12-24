"""永续合约资金费率套利研究与模拟准入计算。

本模块只计算现货/永续合约对冲机会，不发送订单、不管理真实账户。
正资金费率：现货多头 + 永续空头。
负资金费率：现货空头 + 永续多头（必须计入借币成本）。
任何关键数据缺失、过期或成本后收益不为正时均返回 HOLD。
"""

import math


MAX_FUNDING_RATE_ABS = 0.05
MAX_FEE_RATE = 0.01
MAX_SLIPPAGE_RATE = 0.02
MAX_BASIS_RISK_BUFFER_RATE = 0.02
MAX_DATA_AGE_MS = 30_000


def _valid_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _reject(reason):
    return {
        "status": "hold",
        "decision": "HOLD",
        "strategy": "funding_rate_arbitrage",
        "reason": reason,
    }


def evaluate_funding_arbitrage(
    *,
    symbol,
    spot_price,
    perpetual_mark_price,
    predicted_funding_rate,
    funding_interval_hours,
    next_funding_time_ms,
    data_timestamp_ms,
    now_ms,
    holding_period_hours,
    notional_usdt,
    fee_rate,
    slippage_rate,
    basis_risk_buffer_rate,
    funding_haircut=0.5,
    spot_borrow_rate_per_hour=0.0,
    spot_borrow_available=False,
):
    """评估一组等名义价值的现货/永续对冲，返回成本后模拟准入结果。

    predicted_funding_rate 必须是下一结算周期的预测费率（小数形式，
    例如 0.001 表示 0.1%），不能传入历史已结算费率。
    funding_interval_hours 和 next_funding_time_ms 必须来自交易所实际合约信息。
    funding_haircut 对预测资金费收入打折；basis_risk_buffer_rate 是基差风险准备金。
    所有费率均为小数，不接受百分数文本。
    """
    if not isinstance(symbol, str) or not symbol.strip():
        return _reject("交易对名称无效")

    numeric_fields = {
        "spot_price": spot_price,
        "perpetual_mark_price": perpetual_mark_price,
        "predicted_funding_rate": predicted_funding_rate,
        "funding_interval_hours": funding_interval_hours,
        "holding_period_hours": holding_period_hours,
        "notional_usdt": notional_usdt,
        "fee_rate": fee_rate,
        "slippage_rate": slippage_rate,
        "basis_risk_buffer_rate": basis_risk_buffer_rate,
        "funding_haircut": funding_haircut,
        "spot_borrow_rate_per_hour": spot_borrow_rate_per_hour,
    }
    if not all(_valid_number(value) for value in numeric_fields.values()):
        return _reject("套利参数包含无效数字、布尔值或非有限数值")

    timestamp_fields = (next_funding_time_ms, data_timestamp_ms, now_ms)
    if any(
        isinstance(value, bool) or not isinstance(value, int) or value <= 0
        for value in timestamp_fields
    ):
        return _reject("资金费结算时间或行情时间戳无效")

    if spot_price <= 0 or perpetual_mark_price <= 0 or notional_usdt <= 0:
        return _reject("现货价格、合约标记价格和名义金额必须大于零")
    if abs(predicted_funding_rate) > MAX_FUNDING_RATE_ABS:
        return _reject("预测资金费率超出安全校验范围")
    if not 0 < funding_interval_hours <= 24:
        return _reject("必须提供交易所实际资金费结算间隔")
    if not 0 < holding_period_hours <= 24 * 30:
        return _reject("模拟持有周期必须大于零且不超过30天")
    if not 0 <= fee_rate <= MAX_FEE_RATE:
        return _reject("单边手续费率超出允许范围")
    if not 0 <= slippage_rate <= MAX_SLIPPAGE_RATE:
        return _reject("单边滑点率超出允许范围")
    if not 0 <= basis_risk_buffer_rate <= MAX_BASIS_RISK_BUFFER_RATE:
        return _reject("基差风险准备金率无效")
    if not 0 < funding_haircut <= 1:
        return _reject("资金费收入折扣必须大于零且不超过1")
    if spot_borrow_rate_per_hour < 0:
        return _reject("现货借币小时利率不能为负数")
    if not isinstance(spot_borrow_available, bool):
        return _reject("现货借币可用性必须是布尔值")
    if now_ms - data_timestamp_ms < 0 or now_ms - data_timestamp_ms > MAX_DATA_AGE_MS:
        return _reject("预测资金费率行情过期或时间戳位于未来")
    if next_funding_time_ms <= now_ms:
        return _reject("下一次资金费结算时间已过，拒绝使用旧预测")

    interval_ms = int(funding_interval_hours * 60 * 60 * 1000)
    if interval_ms <= 0:
        return _reject("资金费结算间隔换算无效")

    holding_end_ms = now_ms + int(holding_period_hours * 60 * 60 * 1000)
    if next_funding_time_ms > holding_end_ms:
        funding_events = 0
    else:
        funding_events = 1 + (holding_end_ms - next_funding_time_ms) // interval_ms

    if funding_events <= 0:
        return _reject("计划持有期内没有资金费结算，不能构成资金费套利")
    if funding_events > 1:
        return _reject(
            "当前仅支持下一次结算的单期预测；持有期覆盖多次结算时，"
            "必须先接入逐次预测快照，不能重复外推下一期费率"
        )

    if predicted_funding_rate > 0:
        direction = "spot_long_perpetual_short"
        spot_side = "long"
        perpetual_side = "short"
        gross_funding = notional_usdt * predicted_funding_rate * funding_events
        borrow_cost = 0.0
    elif predicted_funding_rate < 0:
        if not spot_borrow_available:
            return _reject("负资金费率套利需要确认现货借币可用，当前未确认")
        direction = "spot_short_perpetual_long"
        spot_side = "short"
        perpetual_side = "long"
        gross_funding = notional_usdt * abs(predicted_funding_rate) * funding_events
        borrow_cost = (
            notional_usdt
            * spot_borrow_rate_per_hour
            * holding_period_hours
        )
    else:
        return _reject("预测资金费率为零，没有资金费收入优势")

    # 两条腿各有开仓和平仓，合计四次成交；按等名义金额保守估算。
    total_trading_fees = notional_usdt * fee_rate * 4
    total_slippage = notional_usdt * slippage_rate * 4
    basis_risk_reserve = notional_usdt * basis_risk_buffer_rate
    haircut_funding = gross_funding * funding_haircut
    expected_net_profit = (
        haircut_funding
        - total_trading_fees
        - total_slippage
        - borrow_cost
        - basis_risk_reserve
    )

    values = (
        gross_funding,
        haircut_funding,
        total_trading_fees,
        total_slippage,
        borrow_cost,
        basis_risk_reserve,
        expected_net_profit,
    )
    if not all(math.isfinite(value) for value in values):
        return _reject("套利收益或成本计算溢出")

    result = {
        "status": "eligible" if expected_net_profit > 0 else "hold",
        "decision": "SIMULATED_CANDIDATE" if expected_net_profit > 0 else "HOLD",
        "strategy": "funding_rate_arbitrage",
        "symbol": symbol.strip().upper(),
        "direction": direction,
        "spot_side": spot_side,
        "perpetual_side": perpetual_side,
        "spot_quantity": notional_usdt / spot_price,
        "perpetual_quantity": notional_usdt / perpetual_mark_price,
        "spot_notional_usdt": notional_usdt,
        "perpetual_notional_usdt": notional_usdt,
        "funding_events": int(funding_events),
        "predicted_funding_rate": predicted_funding_rate,
        "gross_funding_income_usdt": round(gross_funding, 8),
        "haircut_funding_income_usdt": round(haircut_funding, 8),
        "trading_fees_usdt": round(total_trading_fees, 8),
        "estimated_slippage_usdt": round(total_slippage, 8),
        "spot_borrow_cost_usdt": round(borrow_cost, 8),
        "spot_borrow_rate_per_hour": float(spot_borrow_rate_per_hour),
        "basis_risk_reserve_usdt": round(basis_risk_reserve, 8),
        "expected_net_profit_usdt": round(expected_net_profit, 8),
        "expected_net_return_percent": round(
            expected_net_profit / notional_usdt * 100,
            8,
        ),
        "warning": (
            "仅为模拟候选，不代表可执行订单或保证收益；"
            "未建模的基差跳变、保证金/强平、借币可用性、费率变化和成交失败仍可能造成损失。"
        ),
    }
    if expected_net_profit <= 0:
        result["reason"] = "扣除手续费、滑点、借币成本和基差风险准备金后，预期净收益不为正"
    return result
