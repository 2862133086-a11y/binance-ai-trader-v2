"""动态仓位管理模块。

根据止损距离、手续费和滑点计算仓位，并执行普通币与山寨币限制。
仓位金额为名义价值，不是保证金金额。
"""

import math
from decimal import Decimal, InvalidOperation, ROUND_DOWN


MAX_RISK_PERCENT = 0.005
MAX_ALTCOIN_RISK_PERCENT = 0.0025
MAX_POSITION_PERCENT = 0.20
MAX_ALTCOIN_POSITION_PERCENT = 0.05
QUANTITY_DECIMAL_PLACES = 8
_QUANTITY_STEP = Decimal("0.00000001")


def _valid_number(value):
    """检查是否为有限数字，拒绝 bool 和超大整数。"""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False

    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


def _to_decimal(value):
    """通过字符串转换，避免直接从二进制浮点数构造 Decimal。"""
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("数值无法进行精确计算") from None


def calculate_position_size(
    account_balance,
    entry_price,
    stop_loss,
    risk_percent=0.005,
    max_position_percent=0.20,
    is_altcoin=False,
    altcoin_position_limit=0.05,
    direction=None,
    fee_rate=0.0,
    slippage_rate=0.0,
):
    """根据止损距离及交易成本计算允许开仓的仓位。

    risk_percent 是包含预计开平仓手续费和不利滑点后的总风险预算。
    fee_rate 是单边手续费率，开仓和平仓各计一次。
    slippage_rate 是单边不利滑点率，入场和止损退出各计一次。
    成本参数默认 0，以保持旧调用方式的兼容性。

    direction:
        long 或 short。使用非零滑点时必须提供方向。
    """

    values = (
        account_balance,
        entry_price,
        stop_loss,
        risk_percent,
        max_position_percent,
        altcoin_position_limit,
        fee_rate,
        slippage_rate,
    )

    if not all(_valid_number(value) for value in values):
        raise ValueError("所有数值参数必须是有效有限数字")

    if account_balance <= 0 or entry_price <= 0:
        raise ValueError("账户资金和入场价格必须大于 0")

    if stop_loss <= 0:
        raise ValueError("止损价格必须大于 0")

    if not 0 < risk_percent <= MAX_RISK_PERCENT:
        raise ValueError("单笔风险不能超过账户资金的 0.5%")

    if not 0 < max_position_percent <= MAX_POSITION_PERCENT:
        raise ValueError("最大仓位不能超过账户资金的 20%")

    if not 0 < altcoin_position_limit <= MAX_ALTCOIN_POSITION_PERCENT:
        raise ValueError("山寨币仓位不能超过账户资金的 5%")

    if not 0 <= fee_rate <= 0.01:
        raise ValueError("单边手续费率必须在 0 到 1% 之间")

    if not 0 <= slippage_rate <= 0.02:
        raise ValueError("单边滑点率必须在 0 到 2% 之间")

    if not isinstance(is_altcoin, bool):
        raise ValueError("is_altcoin 必须是布尔值")

    if direction is not None:
        if direction not in ("long", "short"):
            raise ValueError("direction 必须是 long 或 short")

        if direction == "long" and stop_loss >= entry_price:
            raise ValueError("做多止损必须低于入场价格")

        if direction == "short" and stop_loss <= entry_price:
            raise ValueError("做空止损必须高于入场价格")
    elif slippage_rate > 0:
        raise ValueError("使用滑点计算时必须提供 long 或 short 方向")

    effective_risk_percent = min(
        risk_percent,
        MAX_ALTCOIN_RISK_PERCENT if is_altcoin else MAX_RISK_PERCENT,
    )

    balance = _to_decimal(account_balance)
    entry = _to_decimal(entry_price)
    stop = _to_decimal(stop_loss)
    risk_ratio = _to_decimal(effective_risk_percent)
    position_ratio = _to_decimal(max_position_percent)
    altcoin_limit_ratio = _to_decimal(altcoin_position_limit)
    fee = _to_decimal(fee_rate)
    slippage = _to_decimal(slippage_rate)

    if direction == "long":
        execution_entry = entry * (Decimal("1") + slippage)
        execution_stop = stop * (Decimal("1") - slippage)
    elif direction == "short":
        execution_entry = entry * (Decimal("1") - slippage)
        execution_stop = stop * (Decimal("1") + slippage)
    else:
        # 兼容未提供方向的旧调用；不利滑点为零。
        execution_entry = entry
        execution_stop = stop

    if execution_entry <= 0 or execution_stop <= 0:
        raise ValueError("滑点后的执行价格必须大于 0")

    gross_loss_per_unit = abs(execution_entry - execution_stop)
    entry_fee_per_unit = execution_entry * fee
    exit_fee_per_unit = execution_stop * fee

    # 每单位总风险包含价格损失、开仓手续费和平仓手续费。
    total_risk_per_unit = (
        gross_loss_per_unit
        + entry_fee_per_unit
        + exit_fee_per_unit
    )

    if not total_risk_per_unit.is_finite() or total_risk_per_unit <= 0:
        raise ValueError("每单位总风险计算结果无效")

    risk_amount = balance * risk_ratio
    quantity_by_risk = risk_amount / total_risk_per_unit

    position_limit = balance * position_ratio

    if is_altcoin:
        position_limit = min(
            position_limit,
            balance * altcoin_limit_ratio,
        )

    if position_limit <= 0:
        raise ValueError("仓位上限无效")

    # 仓位上限按预计实际入场成交价计算，避免滑点后突破名义仓位限制。
    quantity_by_limit = position_limit / execution_entry
    quantity = min(quantity_by_risk, quantity_by_limit)

    if not quantity.is_finite() or quantity <= 0:
        raise ValueError("计算出的仓位数量无效")

    rounded_quantity = quantity.quantize(
        _QUANTITY_STEP,
        rounding=ROUND_DOWN,
    )

    if not rounded_quantity.is_finite() or rounded_quantity <= 0:
        raise ValueError("仓位数量精度处理后无效")

    position_value = rounded_quantity * execution_entry
    actual_risk = rounded_quantity * total_risk_per_unit

    if not position_value.is_finite() or not actual_risk.is_finite():
        raise ValueError("仓位计算结果无效")

    if position_value > position_limit:
        raise ValueError("计算出的名义仓位超过限制")

    if actual_risk > risk_amount:
        raise ValueError("计算出的含成本总风险超过单笔风险上限")

    quantity_result = float(rounded_quantity)
    position_value_result = float(position_value)
    actual_risk_result = float(actual_risk)
    stop_distance_result = float(gross_loss_per_unit)

    result_values = (
        quantity_result,
        position_value_result,
        actual_risk_result,
        stop_distance_result,
    )

    if not all(_valid_number(value) for value in result_values):
        raise ValueError("仓位计算结果超出可用数值范围")

    risk_ratio_result = actual_risk / balance

    return {
        "quantity": quantity_result,
        "position_value": round(position_value_result, 4),
        "risk_amount": round(actual_risk_result, 4),
        "risk_percent": round(float(risk_ratio_result), 6),
        "stop_distance": round(stop_distance_result, 8),
        "is_altcoin": is_altcoin,
    }
