
import pytest

from backend.market_data.market_data_cache import MarketDataCache


def test_update_and_get_latest_price():
    cache = MarketDataCache()

    cache.update_price("btcusdt", 90000)

    assert cache.get_latest_price("BTCUSDT") == 90000


def test_update_price_rejects_invalid_values():
    cache = MarketDataCache()

    for price in [0, -1, float("inf"), float("nan"), "abc", None]:
        with pytest.raises(ValueError):
            cache.update_price("BTCUSDT", price)


def test_update_price_rejects_invalid_symbol():
    cache = MarketDataCache()

    with pytest.raises(ValueError):
        cache.update_price("", 90000)


def test_add_and_get_klines():
    cache = MarketDataCache()

    cache.add_kline("BTCUSDT", {
        "open": 90000,
        "high": 91000,
        "low": 89000,
        "close": 90500,
        "volume": 100,
    })

    result = cache.get_klines("BTCUSDT")

    assert len(result) == 1
    assert result[0]["close"] == 90500


def test_kline_history_respects_maximum_length():
    cache = MarketDataCache(max_klines=3)

    for price in range(1, 6):
        cache.add_kline("BTCUSDT", {
            "close": price,
        })

    result = cache.get_klines("BTCUSDT")

    assert len(result) == 3
    assert [item["close"] for item in result] == [3, 4, 5]


def test_get_klines_with_limit():
    cache = MarketDataCache()

    for price in range(1, 6):
        cache.add_kline("BTCUSDT", {
            "close": price,
        })

    result = cache.get_klines("BTCUSDT", limit=2)

    assert [item["close"] for item in result] == [4, 5]


def test_different_symbols_are_independent():
    cache = MarketDataCache()

    cache.update_price("BTCUSDT", 90000)
    cache.update_price("ETHUSDT", 3000)

    assert cache.get_latest_price("BTCUSDT") == 90000
    assert cache.get_latest_price("ETHUSDT") == 3000


def test_get_unknown_symbol_returns_empty():
    cache = MarketDataCache()

    assert cache.get_latest_price("DOGEUSDT") is None
    assert cache.get_klines("DOGEUSDT") == []


def test_invalid_max_klines():
    for value in [0, -1, 1.5, True]:
        with pytest.raises(ValueError):
            MarketDataCache(max_klines=value)


def test_invalid_kline():
    cache = MarketDataCache()

    with pytest.raises(ValueError):
        cache.add_kline("BTCUSDT", [])

    
def test_invalid_kline_limit():
    cache = MarketDataCache()

    for value in [0, -1, 1.5, True]:
        with pytest.raises(ValueError):
            cache.get_klines("BTCUSDT", limit=value)


def test_clear_one_symbol():
    cache = MarketDataCache()

    cache.update_price("BTCUSDT", 90000)
    cache.update_price("ETHUSDT", 3000)

    cache.add_kline("BTCUSDT", {"close": 90000})
    cache.add_kline("ETHUSDT", {"close": 3000})

    cache.clear("BTCUSDT")

    assert cache.get_latest_price("BTCUSDT") is None
    assert cache.get_klines("BTCUSDT") == []

    assert cache.get_latest_price("ETHUSDT") == 3000
    assert len(cache.get_klines("ETHUSDT")) == 1


def test_clear_all_symbols():
    cache = MarketDataCache()

    cache.update_price("BTCUSDT", 90000)
    cache.add_kline("BTCUSDT", {"close": 90000})

    cache.clear()

    assert cache.get_latest_price("BTCUSDT") is None
    assert cache.get_klines("BTCUSDT") == []


def test_returned_kline_does_not_modify_cache():
    cache = MarketDataCache()

    cache.add_kline("BTCUSDT", {"close": 90000})

    result = cache.get_klines("BTCUSDT")
    result[0]["close"] = 1

    assert cache.get_klines("BTCUSDT")[0]["close"] == 90000


def test_original_kline_does_not_modify_cache():
    cache = MarketDataCache()

    kline = {"close": 90000}
    cache.add_kline("BTCUSDT", kline)

    kline["close"] = 1

    assert cache.get_klines("BTCUSDT")[0]["close"] == 90000
