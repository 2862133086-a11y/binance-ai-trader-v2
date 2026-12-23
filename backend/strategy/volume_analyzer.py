"""成交量分析模块。"""

import math


def _valid_number(value):
    """检查数值是否有效，拒绝布尔值。"""
    if isinstance(value, bool):
        return False

    if not isinstance(value, (int, float)):
        return False

    try:
        return math.isfinite(value)
    except (OverflowError, TypeError, ValueError):
        return False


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

        if "volume" not in candle or "close" not in candle:
            raise ValueError("K线缺少成交量或收盘价")

        raw_volume = candle["volume"]
        raw_close = candle["close"]

        if not _valid_number(raw_volume):
            raise ValueError("成交量必须是有效数字，不能是布尔值")

        if not _valid_number(raw_close):
            raise ValueError("收盘价必须是有效数字，不能是布尔值")

        volume = float(raw_volume)
        close = float(raw_close)

        if volume < 0:
            raise ValueError("成交量不能小于零")

        if close <= 0:
            raise ValueError("收盘价必须大于零")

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
