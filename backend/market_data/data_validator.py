
import time

from backend.market_data.data_validator import (
    validate_price,
    validate_kline,
    validate_timestamp,
    validate_market_data,
)


def test_valid_price():
    assert validate_price(100)
    assert validate_price("100.5")


def test_invalid_price():
    assert not validate_price(0)
    assert not validate_price(-10)
    assert not validate_price("invalid")
    assert not validate_price(float("nan"))
    assert not validate_price(float("inf"))


def test_valid_kline():
    kline = {
        "open": 100,
        "high": 110,
        "low": 90,
        "close": 105,
        "volume": 1000,
    }

    assert validate_kline(kline)


def test_invalid_kline():
    assert not validate_kline(None)
    assert not validate_kline({
        "open": 100,
        "high": 110,
        "low": 90,
        "close": 105,
    })


def test_kline_invalid_high_low():
    kline = {
        "open": 100,
        "high": 95,
        "low": 90,
        "close": 105,
        "volume": 1000,
    }

    assert not validate_kline(kline)


def test_kline_negative_volume():
    kline = {
        "open": 100,
        "high": 110,
        "low": 90,
        "close": 105,
        "volume": -1,
    }

    assert not validate_kline(kline)


def test_kline_zero_volume_allowed():
    kline = {
        "open": 100,
        "high": 110,
        "low": 90,
        "close": 105,
        "volume": 0,
    }

    assert validate_kline(kline)


def test_valid_timestamp_seconds():
    timestamp = time.time()

    assert validate_timestamp(timestamp)


def test_valid_timestamp_milliseconds():
    timestamp = time.time() * 1000

    assert validate_timestamp(timestamp)


def test_old_timestamp_rejected():
    timestamp = time.time() - 60

    assert not validate_timestamp(
        timestamp,
        max_delay=30,
    )


def test_future_timestamp_rejected():
    timestamp = time.time() + 60

    assert not validate_timestamp(timestamp)


def test_invalid_timestamp_rejected():
    assert not validate_timestamp("invalid")
    assert not validate_timestamp(float("nan"))
    assert not validate_timestamp(float("inf"))


def test_valid_market_data():
    data = {
        "price": 100,
        "timestamp": time.time(),
    }

    assert validate_market_data(data)


def test_invalid_market_price_rejected():
    data = {
        "price": -100,
        "timestamp": time.time(),
    }

    assert not validate_market_data(data)


def test_invalid_market_timestamp_rejected():
    data = {
        "price": 100,
        "timestamp": time.time() - 60,
    }

    assert not validate_market_data(data)
