
"""市场结构识别模块。

识别摆动高低点、HH、HL、LH、LL，
并记录摆动点实际确认时间，避免回测未来数据泄漏。
"""

import math


def find_swing_points(klines, left=2, right=2):
    """识别局部高点和低点。

    index：摆动点实际发生的K线位置。
    confirmed_at：右侧K线确认该摆动点的位置。

    回测时必须等到 confirmed_at 才能使用该摆动点。
    """

    if not isinstance(klines, list):
        raise ValueError("K线数据必须是列表")

    if (
        not isinstance(left, int)
        or isinstance(left, bool)
        or not isinstance(right, int)
        or isinstance(right, bool)
        or left < 1
        or right < 1
    ):
        raise ValueError("左右确认周期必须是正整数")

    highs_data = []
    lows_data = []

    for candle in klines:
        if not isinstance(candle, dict):
            raise ValueError("K线数据格式错误")

        try:
            high = float(candle["high"])
            low = float(candle["low"])
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ValueError("K线最高价或最低价格式错误")

        if (
            not math.isfinite(high)
            or not math.isfinite(low)
            or high <= 0
            or low <= 0
            or high < low
        ):
            raise ValueError("K线最高价或最低价无效")

        highs_data.append(high)
        lows_data.append(low)

    swing_highs = []
    swing_lows = []

    for index in range(left, len(klines) - right):

        high = highs_data[index]
        low = lows_data[index]

        # 左侧必须全部低于当前高点
        left_highs = highs_data[index - left:index]

        # 右侧不能有更高的高点
        right_highs = highs_data[index + 1:index + right + 1]

        is_swing_high = (
            all(high > value for value in left_highs)
            and all(high >= value for value in right_highs)
        )

        if is_swing_high:
            swing_highs.append({
                "index": index,
                "confirmed_at": index + right,
                "price": high,
            })

        # 左侧必须全部高于当前低点
        left_lows = lows_data[index - left:index]

        # 右侧不能有更低的低点
        right_lows = lows_data[index + 1:index + right + 1]

        is_swing_low = (
            all(low < value for value in left_lows)
            and all(low <= value for value in right_lows)
        )

        if is_swing_low:
            swing_lows.append({
                "index": index,
                "confirmed_at": index + right,
                "price": low,
            })

    return {
        "swing_highs": swing_highs,
        "swing_lows": swing_lows,
    }


def analyze_market_structure(klines, left=2, right=2):
    """根据已确认的摆动高低点判断市场结构。

    direction:
        bullish / bearish / neutral

    structure:
        bullish / bearish / range / unknown
    """

    points = find_swing_points(
        klines,
        left=left,
        right=right,
    )

    highs = points["swing_highs"]
    lows = points["swing_lows"]

    if len(highs) < 2 or len(lows) < 2:
        return {
            "direction": "neutral",
            "structure": "unknown",
            "signal": "hold",
            "reason": "市场结构数据不足",
            "swing_highs": highs,
            "swing_lows": lows,
        }

    previous_high = highs[-2]["price"]
    latest_high = highs[-1]["price"]

    previous_low = lows[-2]["price"]
    latest_low = lows[-1]["price"]

    higher_high = latest_high > previous_high
    higher_low = latest_low > previous_low

    lower_high = latest_high < previous_high
    lower_low = latest_low < previous_low

    if higher_high and higher_low:
        direction = "bullish"
        structure = "bullish"
        signal = "long"
        reason = "形成更高的高点和更高的低点"

    elif lower_high and lower_low:
        direction = "bearish"
        structure = "bearish"
        signal = "short"
        reason = "形成更低的高点和更低的低点"

    else:
        direction = "neutral"
        structure = "range"
        signal = "hold"
        reason = "高低点结构尚未形成明确方向"

    return {
        "direction": direction,
        "structure": structure,
        "signal": signal,
        "reason": reason,
        "higher_high": higher_high,
        "higher_low": higher_low,
        "lower_high": lower_high,
        "lower_low": lower_low,
        "swing_highs": highs,
        "swing_lows": lows,
    }
