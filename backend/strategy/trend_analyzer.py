
"""市场趋势分析模块。"""

import math


def analyze_trend(prices, short_period=20, long_period=50):
    """通过短期和长期均线判断市场趋势。"""

    if not isinstance(prices, list):
        raise ValueError("价格数据必须是列表")

    if (
        not isinstance(short_period, int)
        or isinstance(short_period, bool)
        or not isinstance(long_period, int)
        or isinstance(long_period, bool)
    ):
        raise ValueError("均线周期必须是整数")

    if short_period <= 0 or long_period <= short_period:
        raise ValueError("均线周期设置错误")

    if len(prices) < long_period:
        return {
            "direction": "neutral",
            "trend": "unknown",
            "signal": "hold",
            "reason": "历史数据不足",
        }

    # 拒绝布尔值，避免 True 被转换成 1.0
    if any(isinstance(price, bool) for price in prices):
        raise ValueError("价格不能是布尔值")

    try:
        values = [float(price) for price in prices]
    except (TypeError, ValueError, OverflowError):
        raise ValueError("价格数据格式错误")

    if any(
        not math.isfinite(price) or price <= 0
        for price in values
    ):
        raise ValueError("价格必须是有效正数")

    short_ma = sum(values[-short_period:]) / short_period
    long_ma = sum(values[-long_period:]) / long_period

    if short_ma > long_ma:
        direction = "bullish"
        trend = "uptrend"
        signal = "long"

    elif short_ma < long_ma:
        direction = "bearish"
        trend = "downtrend"
        signal = "short"

    else:
        direction = "neutral"
        trend = "sideways"
        signal = "hold"

    return {
        "direction": direction,
        "trend": trend,
        "signal": signal,
        "short_ma": round(short_ma, 8),
        "long_ma": round(long_ma, 8),
        "reason": "根据短期和长期均线判断趋势",
    }
