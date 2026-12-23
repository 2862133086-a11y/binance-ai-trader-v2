"""市场结构识别模块。"""


def find_swing_points(klines, left=2, right=2):
    """识别局部高点和低点。"""

    if not isinstance(klines, list):
        raise ValueError("K线数据必须是列表")

    if left < 1 or right < 1:
        raise ValueError("左右确认周期必须大于零")

    highs = []
    lows = []

    for index in range(left, len(klines) - right):
        high = float(klines[index]["high"])
        low = float(klines[index]["low"])

        if any(
            high <= float(klines[j]["high"])
            for j in range(index - left, index)
        ):
            continue

        if any(
            high < float(klines[j]["high"])
            for j in range(index + 1, index + right + 1)
        ):
            highs.append({
                "index": index,
                "price": high,
            })

        if all(
            low < float(klines[j]["low"])
            for j in range(index - left, index)
        ) and all(
            low <= float(klines[j]["low"])
            for j in range(index + 1, index + right + 1)
        ):
            lows.append({
                "index": index,
                "price": low,
            })

    return {
        "swing_highs": highs,
        "swing_lows": lows,
    }


def analyze_market_structure(klines):
    """根据摆动高低点判断市场结构。"""

    points = find_swing_points(klines)

    highs = points["swing_highs"]
    lows = points["swing_lows"]

    if len(highs) < 2 or len(lows) < 2:
        return {
            "structure": "unknown",
            "signal": "hold",
            "reason": "市场结构数据不足",
        }

    higher_high = highs[-1]["price"] > highs[-2]["price"]
    higher_low = lows[-1]["price"] > lows[-2]["price"]

    lower_high = highs[-1]["price"] < highs[-2]["price"]
    lower_low = lows[-1]["price"] < lows[-2]["price"]

    if higher_high and higher_low:
        structure = "bullish"
        signal = "long"

    elif lower_high and lower_low:
        structure = "bearish"
        signal = "short"

    else:
        structure = "range"
        signal = "hold"

    return {
        "structure": structure,
        "signal": signal,
        "swing_highs": highs,
        "swing_lows": lows,
    }
