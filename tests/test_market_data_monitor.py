
import time

import pytest

from backend.market_data.market_data_monitor import (
    MarketDataMonitor,
)


def make_data(
    symbol="BTCUSDT",
    price=90000,
    timestamp=None,
):
    if timestamp is None:
        timestamp = time.time()

    return {
        "symbol": symbol,
        "price": price,
        "timestamp": timestamp,
    }


def test_valid_market_data_is_accepted():
    monitor = MarketDataMonitor()

    assert monitor.check(make_data()) is True


def test_duplicate_timestamp_is_rejected():
    monitor = MarketDataMonitor()
    timestamp = time.time()

    assert monitor.check(
        make_data(timestamp=timestamp)
    ) is True

    assert monitor.check(
        make_data(timestamp=timestamp)
    ) is False


def test_older_timestamp_is_rejected():
    monitor = MarketDataMonitor()
    timestamp = time.time()

    assert monitor.check(
        make_data(timestamp=timestamp)
    ) is True

    assert monitor.check(
        make_data(timestamp=timestamp - 1)
    ) is False


def test_different_symbols_are_tracked_separately():
    monitor = MarketDataMonitor()
    timestamp = time.time()

    assert monitor.check(
        make_data("BTCUSDT", timestamp=timestamp)
    ) is True

    assert monitor.check(
        make_data("ETHUSDT", timestamp=timestamp)
    ) is True


def test_invalid_price_is_rejected():
    monitor = MarketDataMonitor()

    assert monitor.check(
        make_data(price=-1)
    ) is False


def test_missing_symbol_is_rejected():
    monitor = MarketDataMonitor()
    data = make_data()
    del data["symbol"]

    assert monitor.check(data) is False


def test_expired_data_is_rejected():
    monitor = MarketDataMonitor(max_delay=5)

    data = make_data(
        timestamp=time.time() - 10
    )

    assert monitor.check(data) is False


def test_future_timestamp_is_rejected():
    monitor = MarketDataMonitor()

    data = make_data(
        timestamp=time.time() + 100
    )

    assert monitor.check(data) is False


def test_reset_symbol():
    monitor = MarketDataMonitor()
    timestamp = time.time()

    assert monitor.check(
        make_data(timestamp=timestamp)
    ) is True

    monitor.reset("BTCUSDT")

    assert monitor.check(
        make_data(timestamp=timestamp)
    ) is True


def test_reset_all_symbols():
    monitor = MarketDataMonitor()
    timestamp = time.time()

    monitor.check(
        make_data("BTCUSDT", timestamp=timestamp)
    )

    monitor.check(
        make_data("ETHUSDT", timestamp=timestamp)
    )

    monitor.reset()

    assert monitor.check(
        make_data("BTCUSDT", timestamp=timestamp)
    ) is True

    assert monitor.check(
        make_data("ETHUSDT", timestamp=timestamp)
    ) is True


@pytest.mark.parametrize(
    "value",
    [
        -1,
        True,
        float("nan"),
        float("inf"),
        float("-inf"),
    ],
)
def test_invalid_max_delay(value):
    with pytest.raises(ValueError):
        MarketDataMonitor(max_delay=value)


def test_zero_max_delay_is_allowed():
    monitor = MarketDataMonitor(max_delay=0)

    assert monitor.max_delay == 0


def test_invalid_reset_symbol():
    monitor = MarketDataMonitor()

    with pytest.raises(ValueError):
        monitor.reset(123)


def test_empty_reset_symbol_is_rejected():
    monitor = MarketDataMonitor()

    with pytest.raises(ValueError):
        monitor.reset("")


def test_whitespace_reset_symbol_is_rejected():
    monitor = MarketDataMonitor()

    with pytest.raises(ValueError):
        monitor.reset("   ")


def test_reset_symbol_is_case_insensitive():
    monitor = MarketDataMonitor()
    timestamp = time.time()

    assert monitor.check(
        make_data("BTCUSDT", timestamp=timestamp)
    ) is True

    monitor.reset("btcusdt")

    assert monitor.check(
        make_data("BTCUSDT", timestamp=timestamp)
    ) is True


def test_mixed_seconds_and_milliseconds_timestamps_are_normalized():
    monitor = MarketDataMonitor()
    now = time.time()

    assert monitor.check(
        make_data(timestamp=now)
    ) is True

    assert monitor.check(
        make_data(timestamp=(now + 0.5) * 1000)
    ) is True


def test_mixed_timestamp_units_still_reject_older_data():
    monitor = MarketDataMonitor()
    now = time.time()

    assert monitor.check(
        make_data(timestamp=now * 1000)
    ) is True

    assert monitor.check(
        make_data(timestamp=now - 1)
    ) is False
