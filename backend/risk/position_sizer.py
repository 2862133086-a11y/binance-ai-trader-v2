"""动态仓位管理模块。

根据止损距离计算仓位，并执行普通币与山寨币的风险和仓位限制。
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
):
    """根据止损距离计算允许开仓的仓位。

    普通币单笔风险上限：账户资金的 0.5%。
    山寨币单笔风险上限：账户资金的 0.25%。
    普通币最大名义仓位：账户资金的 20%。
    山寨币最大名义仓位：账户资金的 5%。

    direction:
        long 或 short。
        如果提供，会严格检查止损方向。
    """

    values = (
        account_balance,
        entry_price,
        stop_loss,
        risk_percent,
        max_position_percent,
        altcoin_position_limit,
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

    if not isinstance(is_altcoin, bool):
        raise ValueError("is_altcoin 必须是布尔值")

    if direction is not None:
        if direction not in ("long", "short"):
            raise ValueError("direction 必须是 long 或 short")

        if direction == "long" and stop_loss >= entry_price:
            raise ValueError("做多止损必须低于入场价格")

        if direction == "short" and stop_loss <= entry_price:
            raise ValueError("做空止损必须高于入场价格")

    # 山寨币风险比例不得超过 0.25%；普通币不得超过 0.5%。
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

    stop_distance = abs(entry - stop)

    if stop_distance <= 0:
        raise ValueError("止损距离无效")

    risk_amount = balance * risk_ratio
    quantity_by_risk = risk_amount / stop_distance

    position_limit = balance * position_ratio

    if is_altcoin:
        position_limit = min(
            position_limit,
            balance * altcoin_limit_ratio,
        )

    if position_limit <= 0:
        raise ValueError("仓位上限无效")

    quantity_by_limit = position_limit / entry
    quantity = min(quantity_by_risk, quantity_by_limit)

    if not quantity.is_finite() or quantity <= 0:
        raise ValueError("计算出的仓位数量无效")

    # 向下截断到 8 位小数，绝不通过四舍五入放大风险。
    rounded_quantity = quantity.quantize(
        _QUANTITY_STEP,
        rounding=ROUND_DOWN,
    )

    if not rounded_quantity.is_finite() or rounded_quantity <= 0:
        raise ValueError("仓位数量精度处理后无效")

    position_value = rounded_quantity * entry
    actual_risk = rounded_quantity * stop_distance

    if not position_value.is_finite() or not actual_risk.is_finite():
        raise ValueError("仓位计算结果无效")

    if position_value > position_limit:
        raise ValueError("计算出的名义仓位超过限制")

    if actual_risk > risk_amount:
        raise ValueError("计算出的实际风险超过单笔风险上限")

    quantity_result = float(rounded_quantity)
    position_value_result = float(position_value)
    actual_risk_result = float(actual_risk)
    stop_distance_result = float(stop_distance)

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
