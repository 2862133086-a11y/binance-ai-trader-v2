
import pytest

from backend.market_data.kline_integrity_checker import (
    KlineIntegrityChecker,
)


BASE_TIME = 1735689600000
INTERVAL = 300000


def make_kline(open_time):
    return {
        "open_time": open_time,
        "close_time": open_time + INTERVAL - 1,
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
        make_kline(BASE_TIME + INTERVAL),
        make_kline(BASE_TIME + 2 * INTERVAL),
    ]

    result = checker.check(
        klines,
        current_time=BASE_TIME + 3 * INTERVAL,
    )

    assert result["status"] == "success"
    assert result["valid"] is True
    assert result["count"] == 3
    assert result["errors"] == []


def test_missing_kline_is_detected():
    checker = KlineIntegrityChecker("5m")

    klines = [
        make_kline(BASE_TIME),
        make_kline(BASE_TIME + 2 * INTERVAL),
    ]

    result = checker.check(
        klines,
        current_time=BASE_TIME + 3 * INTERVAL,
    )

    assert result["valid"] is False
    assert result["missing_timestamps"] == [
        BASE_TIME + INTERVAL
    ]


def test_duplicate_timestamp_is_detected():
    checker = KlineIntegrityChecker("5m")

    klines = [
        make_kline(BASE_TIME),
        make_kline(BASE_TIME),
    ]

    result = checker.check(
        klines,
        current_time=BASE_TIME + INTERVAL,
    )

    assert result["valid"] is False
    assert result["duplicate_timestamps"] == [
        BASE_TIME
    ]


def test_timestamp_reversal_is_detected():
    checker = KlineIntegrityChecker("5m")

    klines = [
        make_kline(BASE_TIME + INTERVAL),
        make_kline(BASE_TIME),
    ]

    result = checker.check(
        klines,
        current_time=BASE_TIME + 2 * INTERVAL,
    )

    assert result["valid"] is False
    assert any(
        "时间戳倒退" in error
        for error in result["errors"]
    )


def test_invalid_ohlcv_is_detected():
    checker = KlineIntegrityChecker("5m")

    invalid_kline = make_kline(BASE_TIME)
    invalid_kline["high"] = 90

    result = checker.check(
        [invalid_kline],
        current_time=BASE_TIME + INTERVAL,
    )

    assert result["valid"] is False
    assert result["count"] == 0


def test_invalid_open_time_is_detected():
    checker = KlineIntegrityChecker("5m")

    invalid_kline = make_kline(BASE_TIME)
    invalid_kline["open_time"] = -1

    result = checker.check(
        [invalid_kline],
        current_time=BASE_TIME + INTERVAL,
    )

    assert result["valid"] is False
    assert result["count"] == 0


def test_irregular_interval_is_detected():
    checker = KlineIntegrityChecker("5m")

    klines = [
        make_kline(BASE_TIME),
        make_kline(BASE_TIME + 400000),
    ]

    result = checker.check(
        klines,
        current_time=BASE_TIME + 700000,
    )

    assert result["valid"] is False
    assert any(
        "不符合周期" in error
        for error in result["errors"]
    )


def test_empty_klines_are_rejected():
    checker = KlineIntegrityChecker("5m")

    result = checker.check(
        [],
        current_time=BASE_TIME,
    )

    assert result["valid"] is False
    assert result["count"] == 0


def test_unsupported_interval_is_rejected():
    with pytest.raises(ValueError):
        KlineIntegrityChecker("2m")


def test_invalid_input_type_is_rejected():
    checker = KlineIntegrityChecker("5m")

    with pytest.raises(ValueError):
        checker.check("invalid")


def test_close_time_before_open_time_is_detected():
    checker = KlineIntegrityChecker("5m")

    kline = make_kline(BASE_TIME)
    kline["close_time"] = BASE_TIME - 1

    result = checker.check(
        [kline],
        current_time=BASE_TIME + INTERVAL,
    )

    assert result["valid"] is False
    assert result["count"] == 0


def test_incorrect_candle_duration_is_detected():
    checker = KlineIntegrityChecker("5m")

    kline = make_kline(BASE_TIME)
    kline["close_time"] = BASE_TIME + INTERVAL

    result = checker.check(
        [kline],
        current_time=BASE_TIME + 2 * INTERVAL,
    )

    assert result["valid"] is False
    assert any(
        "时间跨度" in error
        for error in result["errors"]
    )


def test_future_open_time_is_detected():
    checker = KlineIntegrityChecker("5m")

    result = checker.check(
        [make_kline(BASE_TIME)],
        current_time=BASE_TIME - 1,
    )

    assert result["valid"] is False
    assert any(
        "位于未来" in error
        for error in result["errors"]
    )


def test_unclosed_kline_is_detected():
    checker = KlineIntegrityChecker("5m")

    result = checker.check(
        [make_kline(BASE_TIME)],
        current_time=BASE_TIME + INTERVAL - 2,
    )

    assert result["valid"] is False
    assert any(
        "尚未收盘" in error
        for error in result["errors"]
    )


def test_invalid_current_time_is_rejected():
    checker = KlineIntegrityChecker("5m")

    with pytest.raises(ValueError):
        checker.check(
            [make_kline(BASE_TIME)],
            current_time=True,
        )
