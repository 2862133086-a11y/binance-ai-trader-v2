
import pytest

from backend.market_data.market_data_cache import MarketDataCache


def valid_kline(close=90500):
    return {
        "open": 90000,
        "high": 91000,
        "low": 89000,
        "close": close,
        "volume": 100,
    }


def test_update_and_get_latest_price():
    cache = MarketDataCache()

    cache.update_price("btcusdt", 90000)

    assert cache.get_latest_price("BTCUSDT") == 90000


def test_update_price_rejects_invalid_values():
    cache = MarketDataCache()

    for price in [0, -1, float("inf"), float("nan"), "abc", None]:
        with pytest.raises(ValueError):
            cache.update_price("BTCUSDT", price)


def test_update_price_rejects_boolean_values():
    cache = MarketDataCache()

    for price in [True, False]:
        with pytest.raises(ValueError):
            cache.update_price("BTCUSDT", price)

    assert cache.get_latest_price("BTCUSDT") is None


def test_update_price_rejects_invalid_symbol():
    cache = MarketDataCache()

    with pytest.raises(ValueError):
        cache.update_price("", 90000)


def test_add_and_get_klines():
    cache = MarketDataCache()

    cache.add_kline("BTCUSDT", valid_kline())

    result = cache.get_klines("BTCUSDT")

    assert len(result) == 1
    assert result[0]["close"] == 90500


def test_kline_history_respects_maximum_length():
    cache = MarketDataCache(max_klines=3)

    for price in [89000, 90000, 90500, 90800, 90900]:
        cache.add_kline("BTCUSDT", valid_kline(close=price))

    result = cache.get_klines("BTCUSDT")

    assert len(result) == 3
    assert [item["close"] for item in result] == [
        90500,
        90800,
        90900,
    ]


def test_get_klines_with_limit():
    cache = MarketDataCache()

    for price in [90000, 90100, 90200, 90300, 90400]:
        cache.add_kline("BTCUSDT", valid_kline(close=price))

    result = cache.get_klines("BTCUSDT", limit=2)

    assert [item["close"] for item in result] == [90300, 90400]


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

    with pytest.raises(ValueError):
        cache.add_kline("BTCUSDT", {})


def test_invalid_kline_limit():
    cache = MarketDataCache()

    for value in [0, -1, 1.5, True]:
        with pytest.raises(ValueError):
            cache.get_klines("BTCUSDT", limit=value)


def test_clear_one_symbol():
    cache = MarketDataCache()

    cache.update_price("BTCUSDT", 90000)
    cache.update_price("ETHUSDT", 3000)

    cache.add_kline("BTCUSDT", valid_kline())
    cache.add_kline("ETHUSDT", valid_kline())

    cache.clear("BTCUSDT")

    assert cache.get_latest_price("BTCUSDT") is None
    assert cache.get_klines("BTCUSDT") == []

    assert cache.get_latest_price("ETHUSDT") == 3000
    assert len(cache.get_klines("ETHUSDT")) == 1


def test_clear_all_symbols():
    cache = MarketDataCache()

    cache.update_price("BTCUSDT", 90000)
    cache.add_kline("BTCUSDT", valid_kline())

    cache.clear()

    assert cache.get_latest_price("BTCUSDT") is None
    assert cache.get_klines("BTCUSDT") == []


def test_returned_kline_does_not_modify_cache():
    cache = MarketDataCache()

    cache.add_kline("BTCUSDT", valid_kline())

    result = cache.get_klines("BTCUSDT")
    result[0]["close"] = 1

    assert cache.get_klines("BTCUSDT")[0]["close"] == 90500


def test_original_kline_does_not_modify_cache():
    cache = MarketDataCache()

    kline = valid_kline()
    cache.add_kline("BTCUSDT", kline)

    kline["close"] = 1

    assert cache.get_klines("BTCUSDT")[0]["close"] == 90500


@pytest.mark.parametrize(
    "kline",
    [
        {},
        {"open": 90000},
        {
            "open": 90000,
            "high": 89000,
            "low": 88000,
            "close": 88500,
            "volume": 100,
        },
        {
            "open": 90000,
            "high": 91000,
            "low": 92000,
            "close": 90500,
            "volume": 100,
        },
        {
            "open": 90000,
            "high": 91000,
            "low": 89000,
            "close": 92000,
            "volume": 100,
        },
        {
            "open": 90000,
            "high": 91000,
            "low": 89000,
            "close": 90500,
            "volume": -1,
        },
        {
            "open": 90000,
            "high": float("inf"),
            "low": 89000,
            "close": 90500,
            "volume": 100,
        },
    ],
)
def test_invalid_ohlcv_is_rejected(kline):
    cache = MarketDataCache()

    with pytest.raises(ValueError):
        cache.add_kline("BTCUSDT", kline)


def test_rejected_kline_does_not_enter_cache():
    cache = MarketDataCache()

    invalid = {
        "open": 90000,
        "high": 89000,
        "low": 88000,
        "close": 88500,
        "volume": 100,
    }

    with pytest.raises(ValueError):
        cache.add_kline("BTCUSDT", invalid)

    assert cache.get_klines("BTCUSDT") == []

def make_interval_kline(open_time, close=105, interval="5m"):
    """生成带周期和开盘时间的测试 K 线。"""
    return {
        "open_time": open_time,
        "open": 100,
        "high": 110,
        "low": 90,
        "close": close,
        "volume": 1000,
        "close_time": open_time + 299999,
        "interval": interval,
    }


def test_duplicate_kline_overwrites_existing_data():
    """相同周期和开盘时间的 K 线不能重复保存。"""
    cache = MarketDataCache()

    first = make_interval_kline(1000, close=105)
    updated = make_interval_kline(1000, close=108)

    cache.add_kline("BTCUSDT", first)
    cache.add_kline("BTCUSDT", updated)

    result = cache.get_klines("BTCUSDT", interval="5m")

    assert len(result) == 1
    assert result[0]["close"] == 108


def test_different_intervals_are_stored_separately():
    """同一交易对的不同周期必须分别保存。"""
    cache = MarketDataCache()

    kline_1m = make_interval_kline(
        1000,
        close=105,
        interval="1m",
    )

    kline_5m = make_interval_kline(
        1000,
        close=110,
        interval="5m",
    )

    cache.add_kline("BTCUSDT", kline_1m)
    cache.add_kline("BTCUSDT", kline_5m)

    result_1m = cache.get_klines(
        "BTCUSDT",
        interval="1m",
    )

    result_5m = cache.get_klines(
        "BTCUSDT",
        interval="5m",
    )

    assert len(result_1m) == 1
    assert len(result_5m) == 1

    assert result_1m[0]["close"] == 105
    assert result_5m[0]["close"] == 110


def test_get_klines_filters_by_interval():
    """查询指定周期时不能混入其他周期。"""
    cache = MarketDataCache()

    cache.add_kline(
        "BTCUSDT",
        make_interval_kline(1000, interval="1m"),
    )

    cache.add_kline(
        "BTCUSDT",
        make_interval_kline(2000, interval="5m"),
    )

    cache.add_kline(
        "BTCUSDT",
        make_interval_kline(3000, interval="15m"),
    )

    result = cache.get_klines(
        "BTCUSDT",
        interval="5m",
    )

    assert len(result) == 1
    assert result[0]["interval"] == "5m"
    assert result[0]["open_time"] == 2000

def test_each_interval_has_independent_cache_capacity():
    """不同周期分别拥有独立的缓存容量。"""
    cache = MarketDataCache(max_klines=2)

    for timestamp in [1000, 2000, 3000]:
        cache.add_kline(
            "BTCUSDT",
            make_interval_kline(
                timestamp,
                interval="1m",
            ),
        )

    for timestamp in [1000, 2000]:
        cache.add_kline(
            "BTCUSDT",
            make_interval_kline(
                timestamp,
                interval="5m",
            ),
        )

    result_1m = cache.get_klines(
        "BTCUSDT",
        interval="1m",
    )

    result_5m = cache.get_klines(
        "BTCUSDT",
        interval="5m",
    )

    assert len(result_1m) == 2
    assert len(result_5m) == 2

    assert result_1m[0]["open_time"] == 2000
    assert result_1m[1]["open_time"] == 3000


def test_batch_write_is_atomic_on_validation_error():
    """批量写入中存在无效数据时，不能留下部分写入。"""
    cache = MarketDataCache()

    original = make_interval_kline(
        1000,
        close=105,
        interval="5m",
    )

    cache.add_kline("BTCUSDT", original)

    valid_new = make_interval_kline(
        2000,
        close=108,
        interval="5m",
    )

    invalid = make_interval_kline(
        3000,
        close=108,
        interval="5m",
    )

    invalid["high"] = 80

    with pytest.raises(ValueError):
        cache.add_klines(
            "BTCUSDT",
            [valid_new, invalid],
        )

    result = cache.get_klines(
        "BTCUSDT",
        interval="5m",
    )

    assert len(result) == 1
    assert result[0]["open_time"] == 1000
    assert result[0]["close"] == 105


@pytest.mark.parametrize(
    "field,value",
    [
        ("close_time", True),
        ("close_time", -1),
        ("close_time", 1.5),
        ("close_time", 999),
    ],
)
def test_invalid_kline_close_time_is_rejected(field, value):
    cache = MarketDataCache()
    kline = make_interval_kline(1000)
    kline[field] = value

    with pytest.raises(ValueError):
        cache.add_kline("BTCUSDT", kline)

    assert cache.get_klines("BTCUSDT") == []


def test_out_of_order_kline_does_not_evict_newer_history():
    """迟到的旧 K 线不能挤掉缓存中较新的交易所时间数据。"""
    cache = MarketDataCache(max_klines=3)

    for timestamp, close in [(2000, 102), (3000, 103), (4000, 104)]:
        cache.add_kline(
            "BTCUSDT",
            make_interval_kline(timestamp, close=close, interval="1m"),
        )

    # 重连补数时，时间戳更旧的数据最后到达。
    cache.add_kline(
        "BTCUSDT",
        make_interval_kline(1000, close=101, interval="1m"),
    )

    result = cache.get_klines("BTCUSDT", interval="1m")
    assert [item["open_time"] for item in result] == [2000, 3000, 4000]
    assert [item["close"] for item in result] == [102, 103, 104]


def test_out_of_order_batch_is_sorted_before_capacity_eviction():
    """同一批次乱序到达时，容量淘汰仍按开盘时间执行。"""
    cache = MarketDataCache(max_klines=3)

    cache.add_klines(
        "BTCUSDT",
        [
            make_interval_kline(5000, close=105, interval="1m"),
            make_interval_kline(1000, close=101, interval="1m"),
            make_interval_kline(4000, close=104, interval="1m"),
            make_interval_kline(2000, close=102, interval="1m"),
            make_interval_kline(3000, close=103, interval="1m"),
        ],
    )

    result = cache.get_klines("BTCUSDT", interval="1m")
    assert [item["open_time"] for item in result] == [3000, 4000, 5000]
