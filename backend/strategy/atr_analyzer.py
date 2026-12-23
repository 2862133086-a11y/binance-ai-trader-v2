"""ATR 平均真实波幅分析模块。"""


def calculate_atr(klines, period=14):
    """
    根据历史K线计算ATR。

    每根K线格式：
    {
        "high": 价格,
        "low": 价格,
        "close": 价格
    }
    """

    if not isinstance(klines, list):
        raise ValueError("K线数据必须是列表")

    if period <= 0:
        raise ValueError("ATR周期必须大于零")

    if len(klines) < period + 1:
        return None

    true_ranges = []

    for index in range(1, len(klines)):
        current = klines[index]
        previous = klines[index - 1]

        try:
            high = float(current["high"])
            low = float(current["low"])
            previous_close = float(previous["close"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("K线数据格式错误")

        if min(high, low, previous_close) <= 0:
            raise ValueError("价格必须大于零")

        if high < low:
            raise ValueError("最高价不能低于最低价")

        true_range = max(
            high - low,
            abs(high - previous_close),
            abs(low - previous_close),
        )

        true_ranges.append(true_range)

    atr = sum(true_ranges[:period]) / period

    for value in true_ranges[period:]:
        atr = (atr * (period - 1) + value) / period

    return round(atr, 8)


def calculate_atr_ratio(atr, current_price):
    """计算ATR占当前价格的百分比。"""

    if atr is None or current_price <= 0:
        return None

    if atr < 0:
        raise ValueError("ATR不能为负数")

    return round(atr / current_price * 100, 4)
