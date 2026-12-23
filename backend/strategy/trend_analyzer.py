"""市场趋势分析模块。"""


def analyze_trend(prices, short_period=20, long_period=50):
    """通过短期和长期均线判断市场趋势。"""

    if not isinstance(prices, list):
        raise ValueError("价格数据必须是列表")

    if short_period <= 0 or long_period <= short_period:
        raise ValueError("均线周期设置错误")

    if len(prices) < long_period:
        return {
            "trend": "unknown",
            "signal": "hold",
            "reason": "历史数据不足",
        }

    try:
        values = [float(price) for price in prices]
    except (TypeError, ValueError):
        raise ValueError("价格数据格式错误")

    if any(price <= 0 for price in values):
        raise ValueError("价格必须大于零")

    short_ma = sum(values[-short_period:]) / short_period
    long_ma = sum(values[-long_period:]) / long_period

    if short_ma > long_ma:
        trend = "uptrend"
        signal = "long"

    elif short_ma < long_ma:
        trend = "downtrend"
        signal = "short"

    else:
        trend = "sideways"
        signal = "hold"

    return {
        "trend": trend,
        "signal": signal,
        "short_ma": round(short_ma, 6),
        "long_ma": round(long_ma, 6),
    }
