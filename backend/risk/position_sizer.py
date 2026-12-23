"""动态仓位管理模块。"""


def calculate_position_size(
    account_balance,
    entry_price,
    stop_loss,
    risk_percent=0.005,
    max_position_percent=0.20,
    is_altcoin=False,
    altcoin_position_limit=0.05,
):
    """
    根据止损距离计算仓位。

    默认单笔风险：账户资金的 0.5%
    默认最大仓位：账户资金的 20%
    山寨币最大仓位：账户资金的 5%

    返回的 position_value 是仓位名义价值，
    不是保证金金额。
    """

    values = [
        account_balance,
        entry_price,
        stop_loss,
        risk_percent,
        max_position_percent,
        altcoin_position_limit,
    ]

    if not all(isinstance(v, (int, float)) for v in values):
        raise TypeError("所有参数必须是数字")

    if account_balance <= 0 or entry_price <= 0:
        raise ValueError("账户资金和入场价格必须大于 0")

    if stop_loss <= 0:
        raise ValueError("止损价格必须大于 0")

    if not 0 < risk_percent <= 0.01:
        raise ValueError("risk_percent 必须在 0 到 1% 之间")

    if not 0 < max_position_percent <= 1:
        raise ValueError("最大仓位比例必须在 0 到 100% 之间")

    if not 0 < altcoin_position_limit <= 1:
        raise ValueError("山寨币仓位限制必须在 0 到 100% 之间")

    stop_distance = abs(entry_price - stop_loss)

    if stop_distance == 0:
        raise ValueError("止损距离不能为 0")

    risk_amount = account_balance * risk_percent

    # 根据允许亏损金额计算数量
    quantity = risk_amount / stop_distance

    # 根据最大仓位价值限制数量
    position_limit = account_balance * max_position_percent

    # 山寨币进一步限制仓位
    if is_altcoin:
        position_limit = min(
            position_limit,
            account_balance * altcoin_position_limit,
        )

    max_quantity = position_limit / entry_price

    quantity = min(quantity, max_quantity)

    position_value = quantity * entry_price

    actual_risk = quantity * stop_distance

    return {
        "quantity": round(quantity, 8),
        "position_value": round(position_value, 4),
        "risk_amount": round(actual_risk, 4),
        "risk_percent": round(actual_risk / account_balance, 6),
        "stop_distance": round(stop_distance, 8),
        "is_altcoin": is_altcoin,
    }
