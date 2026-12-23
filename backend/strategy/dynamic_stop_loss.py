"""基于市场结构和 ATR 的动态止损模块。"""


def calculate_dynamic_stop(
    direction,
    entry_price,
    atr,
    structure_price,
    atr_multiplier=1.5,
):
    """
    计算动态止损价格。

    direction:
        long 或 short

    entry_price:
        入场价格

    atr:
        ATR 数值

    structure_price:
        做多时传入结构低点；
        做空时传入结构高点。

    atr_multiplier:
        ATR 缓冲系数，默认 1.5。
        后续需要通过回测优化。
    """

    if direction not in ("long", "short"):
        raise ValueError("direction 必须是 long 或 short")

    values = [entry_price, atr, structure_price, atr_multiplier]

    if not all(isinstance(v, (int, float)) for v in values):
        raise TypeError("价格、ATR 和缓冲系数必须是数字")

    if entry_price <= 0 or structure_price <= 0:
        raise ValueError("价格必须大于 0")

    if atr <= 0 or atr_multiplier <= 0:
        raise ValueError("ATR 和缓冲系数必须大于 0")

    buffer = atr * atr_multiplier

    if direction == "long":
        if structure_price >= entry_price:
            raise ValueError("做多结构低点必须低于入场价格")

        stop_loss = structure_price - buffer

        if stop_loss <= 0:
            raise ValueError("计算出的止损价格无效")

    else:
        if structure_price <= entry_price:
            raise ValueError("做空结构高点必须高于入场价格")

        stop_loss = structure_price + buffer

    risk_distance = abs(entry_price - stop_loss)

    risk_ratio = risk_distance / entry_price

    return {
        "direction": direction,
        "entry_price": entry_price,
        "stop_loss": round(stop_loss, 8),
        "risk_distance": round(risk_distance, 8),
        "risk_ratio": round(risk_ratio, 6),
        "atr_multiplier": atr_multiplier,
    }
