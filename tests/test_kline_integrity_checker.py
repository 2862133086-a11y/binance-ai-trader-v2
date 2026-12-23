
import pytest

from backend.market_data.kline_integrity_checker import (
    KlineIntegrityChecker,
)


BASE_TIME = 1735689600000


def make_kline(open_time):
    return {
        "open_time": open_time,
        "open": 100,
        "high": 105,
        "low": 99,
        "close": 103,
        "volume": 1000,
    }


def test_valid_continuous_klines():
    checker = KlineIntegrityChecker("5m")

    klines = [
        make_kline(BASE_TIME),
        make_kline(BASE_TIME + 300000),
        make_kline(BASE_TIME + 600000),
    ]

    result = checker.check(klines)

    assert result["status"] == "success"
    assert result["valid"] is True
    assert result["count"] == 3
    assert result["errors"] == []


def test_missing_kline_is_detected():
    checker = KlineIntegrityChecker("5m")

    klines = [
        make_kline(BASE_TIME),
        make_kline(BASE_TIME + 600000),
    ]

    result = checker.check(klines)

    assert result["valid"] is False
    assert result["missing_timestamps"] == [
        BASE_TIME + 300000
    ]


def test_duplicate_timestamp_is_detected():
    checker = KlineIntegrityChecker("5m")

    klines = [
        make_kline(BASE_TIME),
        make_kline(BASE_TIME),
    ]

    result = checker.check(klines)

    assert result["valid"] is False
    assert result["duplicate_timestamps"] == [
        BASE_TIME
    ]


def test_timestamp_reversal_is_detected():
    checker = KlineIntegrityChecker("5m")

    klines = [
        make_kline(BASE_TIME + 300000),
        make_kline(BASE_TIME),
    ]

    result = checker.check(klines)

    assert result["valid"] is False
    assert any(
        "时间戳倒退" in error
        for error in result["errors"]
    )


def test_invalid_ohlcv_is_detected():
    checker = KlineIntegrityChecker("5m")

    invalid_kline = make_kline(BASE_TIME)
    invalid_kline["high"] = 90

    result = checker.check([
        invalid_kline
    ])

    assert result["valid"] is False
    assert result["count"] == 0


def test_invalid_open_time_is_detected():
    checker = KlineIntegrityChecker("5m")

    invalid_kline = make_kline(BASE_TIME)
    invalid_kline["open_time"] = -1

    result = checker.check([
        invalid_kline
    ])

    assert result["valid"] is False
    assert result["count"] == 0


def test_irregular_interval_is_detected():
    checker = KlineIntegrityChecker("5m")

    klines = [
        make_kline(BASE_TIME),
        make_kline(BASE_TIME + 400000),
    ]

    result = checker.check(klines)

    assert result["valid"] is False
    assert any(
        "不符合周期" in error
        for error in result["errors"]
    )


def test_empty_klines_are_rejected():
    checker = KlineIntegrityChecker("5m")

    result = checker.check([])

    assert result["valid"] is False
    assert result["count"] == 0


def test_unsupported_interval_is_rejected():
    with pytest.raises(ValueError):
        KlineIntegrityChecker("2m")


def test_invalid_input_type_is_rejected():
    checker = KlineIntegrityChecker("5m")

    with pytest.raises(ValueError):
        checker.check("invalid")
