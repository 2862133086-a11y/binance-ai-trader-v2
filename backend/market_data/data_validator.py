
"""行情数据校验模块。"""

import math
import time


def validate_price(price):
    """检查价格是否为有效正数。"""

    if isinstance(price, bool):
        return False

    try:
        value = float(price)

        return math.isfinite(value) and value > 0

    except (TypeError, ValueError, OverflowError):
        return False


def validate_kline(kline):
    """检查K线数据是否有效。"""

    if not isinstance(kline, dict):
        return False

    required_fields = [
        "open",
        "high",
        "low",
        "close",
        "volume",
    ]

    values = {}

    for field in required_fields:
        if isinstance(kline.get(field), bool):
            return False

        try:
            value = float(kline[field])

        except (KeyError, TypeError, ValueError, OverflowError):
            return False

        if not math.isfinite(value) or value < 0:
            return False

        values[field] = value

    open_price = values["open"]
    high_price = values["high"]
    low_price = values["low"]
    close_price = values["close"]
    volume = values["volume"]

    if min(open_price, high_price, low_price, close_price) <= 0:
        return False

    if high_price < max(open_price, close_price, low_price):
        return False

    if low_price > min(open_price, close_price, high_price):
        return False

    if volume < 0:
        return False

    return True


def validate_timestamp(timestamp, max_delay=30):
    """检查实时行情时间戳是否有效。

    支持秒和毫秒两种格式。
    max_delay：允许的最大行情延迟，单位为秒。
    """

    if isinstance(timestamp, bool) or isinstance(max_delay, bool):
        return False

    try:
        timestamp = float(timestamp)
        max_delay = float(max_delay)

        if not math.isfinite(timestamp):
            return False

        if not math.isfinite(max_delay) or max_delay < 0:
            return False

        # 毫秒时间戳转换为秒
        if timestamp > 100000000000:
            timestamp /= 1000

        now = time.time()
        delay = now - timestamp

        # 拒绝未来时间戳和过期行情
        return 0 <= delay <= max_delay

    except (TypeError, ValueError, OverflowError):
        return False


def validate_market_data(data, max_delay=30):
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
