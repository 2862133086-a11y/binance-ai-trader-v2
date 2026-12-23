
"""异常价格跳变检测模块。"""

import math


def is_price_jump(
    previous_price,
    current_price,
    max_change_pct,
):
    """
    检测价格变化是否超过设定阈值。

    max_change_pct 使用小数表示：
    0.05 代表 5%。

    返回：
    True：价格变化超过阈值。
    False：没有超过阈值。

    注意：这里只标记异常，不代表行情一定错误。
    """

    values = {
        "previous_price": previous_price,
        "current_price": current_price,
        "max_change_pct": max_change_pct,
    }

    for name, value in values.items():
        if isinstance(value, bool):
            raise ValueError(f"{name} 不能是布尔值")

        if not isinstance(value, (int, float, str)):
            raise ValueError(f"{name} 必须是有效数字")

        if isinstance(value, str) and not value.strip():
            raise ValueError(f"{name} 不能为空")

    try:
        previous_price = float(previous_price)
        current_price = float(current_price)
        max_change_pct = float(max_change_pct)

    except (TypeError, ValueError, OverflowError):
        raise ValueError("价格和阈值必须是有效数字")

    if not all(
        math.isfinite(value)
        for value in (
            previous_price,
            current_price,
            max_change_pct,
        )
    ):
        raise ValueError("价格和阈值必须是有限数字")

    if previous_price <= 0 or current_price <= 0:
        raise ValueError("价格必须大于零")

    if not 0 < max_change_pct < 1:
        raise ValueError("变化阈值必须在 0 和 1 之间")

    change_pct = abs(
        current_price - previous_price
    ) / previous_price

    return change_pct > max_change_pct
