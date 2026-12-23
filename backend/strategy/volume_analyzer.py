"""成交量分析模块。"""


def analyze_volume(klines, period=20):
    """
    分析成交量变化。

    返回：
    - 当前成交量
    - 平均成交量
    - 成交量相对倍数
    - 成交量状态
    - 价格与成交量是否配合
    """

    if not klines:
        return {"status": "insufficient_data"}

    if period < 1:
        raise ValueError("period 必须大于 0")

    if len(klines) < period:
        return {"status": "insufficient_data"}

    volumes = []

    for candle in klines:
        volume = float(candle["volume"])

        if volume < 0:
            raise ValueError("成交量不能小于 0")

        volumes.append(volume)

    current_volume = volumes[-1]
    average_volume = sum(volumes[-period:]) / period

    if average_volume == 0:
        volume_ratio = 0
    else:
        volume_ratio = current_volume / average_volume

    if volume_ratio >= 2:
        status = "high"
    elif volume_ratio >= 1.2:
        status = "above_average"
    elif volume_ratio <= 0.5:
        status = "low"
    else:
        status = "normal"

    previous_close = float(klines[-2]["close"]) if len(klines) >= 2 else 0
    current_close = float(klines[-1]["close"])

    if current_close > previous_close:
        price_direction = "up"
    elif current_close < previous_close:
        price_direction = "down"
    else:
        price_direction = "flat"

    return {
        "status": status,
        "current_volume": current_volume,
        "average_volume": average_volume,
        "volume_ratio": round(volume_ratio, 4),
        "price_direction": price_direction,
    }
