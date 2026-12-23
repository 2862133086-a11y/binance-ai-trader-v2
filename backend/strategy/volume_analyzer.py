
"""成交量分析模块。"""

import math


def analyze_volume(klines, period=20):
    """分析成交量变化。

    使用当前K线之前的 period 根K线计算平均成交量，
    避免当前成交量影响自己的比较基准。

    注意：传入的数据应当是已经收盘的K线。
    """

    if not isinstance(klines, list):
        raise ValueError("K线数据必须是列表")

    if (
        not isinstance(period, int)
        or isinstance(period, bool)
        or period < 1
    ):
        raise ValueError("period 必须是正整数")

    if len(klines) < period + 1:
        return {
            "status": "insufficient_data",
            "reason": "历史成交量数据不足",
        }

    volumes = []
    closes = []

    for candle in klines:
        if not isinstance(candle, dict):
            raise ValueError("K线数据格式错误")

        try:
            volume = float(candle["volume"])
            close = float(candle["close"])
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ValueError("成交量或收盘价格式错误")

        if not math.isfinite(volume) or volume < 0:
            raise ValueError("成交量必须是有效的非负数")

        if not math.isfinite(close) or close <= 0:
            raise ValueError("收盘价必须是有效正数")

        volumes.append(volume)
        closes.append(close)

    current_volume = volumes[-1]

    # 只使用当前K线之前的成交量作为比较基准
    previous_volumes = volumes[-period - 1:-1]
    average_volume = sum(previous_volumes) / period

    # 历史平均成交量为零时，不制造虚假的放量倍数
    if average_volume == 0:
        return {
            "status": "unknown",
            "current_volume": current_volume,
            "average_volume": 0,
            "volume_ratio": None,
            "price_direction": "unknown",
            "volume_signal": "unknown",
            "reason": "历史平均成交量为零，无法比较",
        }

    volume_ratio = current_volume / average_volume

    if not math.isfinite(volume_ratio):
        raise ValueError("成交量倍数计算结果无效")

    if volume_ratio >= 2:
        status = "high"
    elif volume_ratio >= 1.2:
        status = "above_average"
    elif volume_ratio <= 0.5:
        status = "low"
    else:
        status = "normal"

    previous_close = closes[-2]
    current_close = closes[-1]

    if current_close > previous_close:
        price_direction = "up"
    elif current_close < previous_close:
        price_direction = "down"
    else:
        price_direction = "flat"

    # 判断价格变化是否得到成交量配合
    if status in ("high", "above_average"):
        if price_direction == "up":
            volume_signal = "bullish_confirmation"
        elif price_direction == "down":
            volume_signal = "bearish_confirmation"
        else:
            volume_signal = "neutral"
    else:
        volume_signal = "weak_confirmation"

    return {
        "status": status,
        "current_volume": current_volume,
        "average_volume": round(average_volume, 8),
        "volume_ratio": round(volume_ratio, 4),
        "price_direction": price_direction,
        "volume_signal": volume_signal,
    }
