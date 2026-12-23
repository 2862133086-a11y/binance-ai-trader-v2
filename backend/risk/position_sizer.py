
"""动态仓位管理模块。

根据止损距离计算仓位，并执行山寨币仓位限制。
仓位金额为名义价值，不是保证金金额。
"""

import math


MAX_RISK_PERCENT = 0.005
MAX_POSITION_PERCENT = 0.20
MAX_ALTCOIN_POSITION_PERCENT = 0.05


def _valid_number(value):
    """检查是否为有限数字，拒绝 bool。"""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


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

    默认单笔风险：账户资金的 0.5%
    默认最大仓位：账户资金的 20%
    山寨币最大仓位：账户资金的 5%

    direction:
        long 或 short。
        如果提供，会严格检查止损方向。
    """

    values = [
        account_balance,
        entry_price,
        stop_loss,
        risk_percent,
        max_position_percent,
        altcoin_position_limit,
    ]

    if not all(_valid_number(value) for value in values):
        raise TypeError("所有数值参数必须是有效数字")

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

    stop_distance = abs(entry_price - stop_loss)

    if stop_distance <= 0:
        raise ValueError("止损距离不能为 0")

    # 根据最大允许亏损计算理论仓位
    risk_amount = account_balance * risk_percent
    quantity_by_risk = risk_amount / stop_distance

    # 根据仓位比例计算最大允许名义价值
    position_limit = account_balance * max_position_percent

    # 山寨币额外限制在账户资金的 5% 以内
    if is_altcoin:
        position_limit = min(
            position_limit,
            account_balance * altcoin_position_limit,
        )

    quantity_by_limit = position_limit / entry_price

    # 采用更严格的数量限制
    quantity = min(
        quantity_by_risk,
        quantity_by_limit,
    )

    position_value = quantity * entry_price
    actual_risk = quantity * stop_distance

    if not all(
        _valid_number(value)
        for value in (quantity, position_value, actual_risk)
    ):
        raise ValueError("仓位计算结果无效")

    return {
        "quantity": round(quantity, 8),
        "position_value": round(position_value, 4),
        "risk_amount": round(actual_risk, 4),
        "risk_percent": round(actual_risk / account_balance, 6),
        "stop_distance": round(stop_distance, 8),
        "is_altcoin": is_altcoin,
    }
