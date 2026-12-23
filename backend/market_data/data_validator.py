"""行情数据校验模块。"""

import math
import time


def validate_price(price):
    """检查价格是否为有效正数。"""
    try:
        value = float(price)
        return math.isfinite(value) and value > 0
    except (TypeError, ValueError):
        return False


def validate_kline(kline):
    """检查K线数据是否有效。"""

    required_fields = [
        "open", "high", "low", "close", "volume"
    ]

    if not isinstance(kline, dict):
        return False

    values = {}

    for field in required_fields:
        try:
            value = float(kline[field])
        except (KeyError, TypeError, ValueError):
            return False

        if not math.isfinite(value) or value < 0:
            return False

        values[field] = value

    o = values["open"]
    h = values["high"]
    l = values["low"]
    c = values["close"]
    v = values["volume"]

    if min(o, h, l, c) <= 0:
        return False

    if h < max(o, c, l):
        return False

    if l > min(o, c, h):
        return False

    return True


def validate_timestamp(timestamp, max_delay=10):
    """检查实时行情时间戳是否有效。"""

    try:
        timestamp = float(timestamp)
        max_delay = float(max_delay)

        if not math.isfinite(timestamp):
            return False

        if not math.isfinite(max_delay) or max_delay < 0:
            return False

        if timestamp > 100000000000:
            timestamp /= 1000

        delay = time.time() - timestamp

        return 0 <= delay <= max_delay

    except (TypeError, ValueError):
        return False


def validate_market_data(data, max_delay=10):
    """综合检查实时行情数据。"""

    if not isinstance(data, dict):
        return False

    if not validate_price(data.get("price")):
        return False

    if not validate_timestamp(
        data.get("timestamp"),
        max_delay=max_delay,
    ):
        return False

    return True
