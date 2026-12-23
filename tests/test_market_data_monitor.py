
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


def test_invalid_max_delay():
    with pytest.raises(ValueError):
        MarketDataMonitor(max_delay=-1)

    with pytest.raises(ValueError):
        MarketDataMonitor(max_delay=True)


def test_invalid_reset_symbol():
    monitor = MarketDataMonitor()

    with pytest.raises(ValueError):
        monitor.reset(123)
