"""
行情数据校验模块
负责检查市场数据的完整性、有效性和时间延迟。
"""

import time


def validate_price(price):
    """检查价格是否有效。"""
    try:
        return float(price) > 0
    except (TypeError, ValueError):
        return False


def validate_kline(kline):
    """检查K线数据是否有效。"""
    required_fields = [
        "open",
        "high",
        "low",
        "close",
        "volume",
    ]

    if not isinstance(kline, dict):
        return False

    for field in required_fields:
        if field not in kline:
            return False

        try:
            value = float(kline[field])
        except (TypeError, ValueError):
            return False

        if value < 0:
            return False

    open_price = float(kline["open"])
    high_price = float(kline["high"])
    low_price = float(kline["low"])
    close_price = float(kline["close"])

    if min(open_price, high_price, low_price, close_price) <= 0:
        return False

    if high_price < max(open_price, close_price, low_price):
        return False

    if low_price > min(open_price, close_price, high_price):
        return False

    return True


def validate_timestamp(timestamp, max_delay=10):
    """检查行情数据是否过期，默认允许延迟10秒。"""
    try:
        timestamp = float(timestamp)

        if timestamp > 100000000000:
            timestamp /= 1000

        delay = time.time() - timestamp

        return 0 <= delay <= max_delay

    except (TypeError, ValueError):
        return False


def validate_market_data(data):
    """综合检查行情数据。"""
    if not isinstance(data, dict):
        return False

    if not validate_price(data.get("price")):
        return False

    if not validate_timestamp(data.get("timestamp")):
        return False

    return True
