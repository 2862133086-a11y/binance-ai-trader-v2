"""行情数据校验模块测试。"""

import time

import pytest

from backend.market_data.data_validator import (
    validate_kline,
    validate_market_data,
    validate_price,
    validate_timestamp,
)


@pytest.mark.parametrize("price", [True, False, 0, -1, float("nan"), float("inf"), None, "bad"])
def test_validate_price_rejects_invalid_values(price):
    assert validate_price(price) is False


@pytest.mark.parametrize("price", [1, 1.25, "2.5"])
def test_validate_price_accepts_positive_finite_values(price):
    assert validate_price(price) is True


@pytest.mark.parametrize("field", ["open", "high", "low", "close", "volume"])
def test_validate_kline_rejects_boolean_ohlcv(field):
    kline = {
        "open": 10,
        "high": 12,
        "low": 9,
        "close": 11,
        "volume": 100,
    }
    kline[field] = True
    assert validate_kline(kline) is False


@pytest.mark.parametrize(
    "kline",
    [
        None,
        [],
        {},
        {"open": 10, "high": 9, "low": 8, "close": 9, "volume": 1},
        {"open": 10, "high": 12, "low": 11, "close": 9, "volume": 1},
        {"open": 10, "high": 12, "low": 8, "close": 9, "volume": -1},
        {"open": 10, "high": float("inf"), "low": 8, "close": 9, "volume": 1},
    ],
)
def test_validate_kline_rejects_invalid_ohlcv(kline):
    assert validate_kline(kline) is False


def test_validate_kline_accepts_valid_ohlcv():
    assert validate_kline({
        "open": 10,
        "high": 12,
        "low": 8,
        "close": 11,
        "volume": 100,
    }) is True


@pytest.mark.parametrize("timestamp", [True, False, float("nan"), float("inf"), None, "bad"])
def test_validate_timestamp_rejects_invalid_timestamp(timestamp):
    assert validate_timestamp(timestamp) is False


@pytest.mark.parametrize("max_delay", [True, False, -1, float("nan"), float("inf")])
def test_validate_timestamp_rejects_invalid_max_delay(max_delay):
    assert validate_timestamp(time.time(), max_delay=max_delay) is False


def test_validate_timestamp_accepts_recent_seconds_and_milliseconds():
    now = time.time()
    assert validate_timestamp(now, max_delay=5) is True
    assert validate_timestamp(now * 1000, max_delay=5) is True


def test_validate_timestamp_rejects_stale_and_future_values():
    now = time.time()
    assert validate_timestamp(now - 60, max_delay=5) is False
    assert validate_timestamp(now + 60, max_delay=5) is False


def test_validate_market_data_rejects_boolean_price():
    assert validate_market_data({
        "price": True,
        "timestamp": time.time(),
    }) is False


def test_validate_market_data_accepts_valid_payload():
    assert validate_market_data({
        "price": 100,
        "timestamp": time.time(),
    }) is True
