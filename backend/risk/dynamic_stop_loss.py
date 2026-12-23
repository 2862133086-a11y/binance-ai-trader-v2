
"""基于市场结构和 ATR 的动态止损模块。"""

import math


def _valid_number(value):
    """检查是否为有效有限数字，拒绝 bool 和超大整数。"""

    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False

    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


def calculate_dynamic_stop(
    direction,
    entry_price,
    atr,
    structure_price,
    atr_multiplier=1.5,
):
    """根据市场结构和 ATR 计算动态止损价格。"""

    if direction not in ("long", "short"):
        raise ValueError("direction 必须是 long 或 short")

    values = (
        entry_price,
        atr,
        structure_price,
        atr_multiplier,
    )

    if not all(_valid_number(value) for value in values):
        raise ValueError("价格、ATR 和缓冲系数必须是有效有限数字")

    if entry_price <= 0 or structure_price <= 0:
        raise ValueError("价格必须大于 0")

    if atr <= 0 or atr_multiplier <= 0:
        raise ValueError("ATR 和缓冲系数必须大于 0")

    if direction == "long":
        if structure_price >= entry_price:
            raise ValueError("做多结构低点必须低于入场价格")
    else:
        if structure_price <= entry_price:
            raise ValueError("做空结构高点必须高于入场价格")

    buffer = atr * atr_multiplier

    if not _valid_number(buffer) or buffer <= 0:
        raise ValueError("ATR 缓冲计算结果无效")

    if direction == "long":
        stop_loss = structure_price - buffer
    else:
        stop_loss = structure_price + buffer

    if not _valid_number(stop_loss) or stop_loss <= 0:
        raise ValueError("计算出的止损价格无效")

    if direction == "long" and stop_loss >= entry_price:
        raise ValueError("做多止损必须低于入场价格")

    if direction == "short" and stop_loss <= entry_price:
        raise ValueError("做空止损必须高于入场价格")

    risk_distance = abs(entry_price - stop_loss)

    if not _valid_number(risk_distance) or risk_distance <= 0:
        raise ValueError("止损距离无效")

    risk_ratio = risk_distance / entry_price

    if not _valid_number(risk_ratio) or risk_ratio <= 0:
        raise ValueError("风险比例无效")

    rounded_stop = round(stop_loss, 8)
    rounded_distance = round(risk_distance, 8)
    rounded_ratio = round(risk_ratio, 6)

    if not all(
        _valid_number(value)
        for value in (
            rounded_stop,
            rounded_distance,
            rounded_ratio,
        )
    ):
        raise ValueError("止损结果精度处理后无效")

    return {
        "direction": direction,
        "entry_price": entry_price,
        "stop_loss": rounded_stop,
        "risk_distance": rounded_distance,
        "risk_ratio": rounded_ratio,
        "atr_multiplier": atr_multiplier,
    }
