
import json
import time
from unittest.mock import Mock

import pytest

from backend.market_data.kline_provider import (
    BinanceKlineProvider,
)
from backend.market_data.market_data_cache import (
    MarketDataCache,
)


def make_raw_kline(
    open_time=None,
    close_time=None,
    open_price="100",
    high="110",
    low="90",
    close="105",
    volume="1000",
):
    if open_time is None:
        open_time = int(time.time() * 1000) - 120000

    if close_time is None:
        close_time = open_time + 59999

    return [
        open_time,
        open_price,
        high,
        low,
        close,
        volume,
        close_time,
        "100000",
        100,
        "500",
        "50000",
        "0",
    ]


def fake_response(payload):
    response = Mock()
    response.read.return_value = json.dumps(payload).encode("utf-8")
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    return response


def test_default_cache_is_created():
    provider = BinanceKlineProvider()

    assert isinstance(provider.cache, MarketDataCache)


def test_external_cache_is_used():
    cache = MarketDataCache()

    provider = BinanceKlineProvider(cache=cache)

    assert provider.cache is cache


def test_invalid_cache_is_rejected():
    with pytest.raises(ValueError):
        BinanceKlineProvider(cache={})


def test_invalid_timeout_is_rejected():
    for value in [0, -1, float("inf"), float("nan"), True]:
        with pytest.raises(ValueError):
            BinanceKlineProvider(timeout=value)


def test_validate_symbol():
    assert BinanceKlineProvider._validate_symbol(
        "btcusdt"
    ) == "BTCUSDT"

    for symbol in ["", "BTC-USDT", 123]:
        with pytest.raises(ValueError):
            BinanceKlineProvider._validate_symbol(symbol)


def test_validate_interval():
    assert BinanceKlineProvider._validate_interval("5m") == "5m"

    for interval in ["10m", "", None]:
        with pytest.raises(ValueError):
            BinanceKlineProvider._validate_interval(interval)


def test_validate_limit():
    assert BinanceKlineProvider._validate_limit(500) == 500

    for limit in [0, -1, 1501, 1.5, True]:
        with pytest.raises(ValueError):
            BinanceKlineProvider._validate_limit(limit)


def test_parse_valid_kline():
    raw = make_raw_kline()

    result = BinanceKlineProvider._parse_kline(raw)

    assert result is not None
    assert result["open"] == 100
    assert result["high"] == 110
    assert result["low"] == 90
    assert result["close"] == 105
    assert result["volume"] == 1000


def test_parse_invalid_kline():
    invalid = [
        [],
        ["bad"],
        make_raw_kline(high="80"),
        make_raw_kline(volume="-1"),
        make_raw_kline(close="nan"),
    ]

    for raw in invalid:
        assert BinanceKlineProvider._parse_kline(raw) is None


def test_parse_kline_rejects_invalid_time():
    raw = make_raw_kline()
    raw[0] = -1

    assert BinanceKlineProvider._parse_kline(raw) is None


def test_parse_kline_rejects_close_before_open():
    raw = make_raw_kline()
    raw[6] = raw[0] - 1

    assert BinanceKlineProvider._parse_kline(raw) is None


def test_fetch_klines_success(monkeypatch):
    provider = BinanceKlineProvider()

    raw = make_raw_kline()

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen",
        lambda *args, **kwargs: fake_response([raw]),
    )

    result = provider.fetch_klines(
        "BTCUSDT",
        interval="5m",
        limit=100,
    )

    assert result["status"] == "success"
    assert result["symbol"] == "BTCUSDT"
    assert result["interval"] == "5m"
    assert result["count"] == 1


def test_fetch_klines_excludes_unclosed_kline(monkeypatch):
    provider = BinanceKlineProvider()

    now = int(time.time() * 1000)

    closed = make_raw_kline(
        open_time=now - 120000,
        close_time=now - 60001,
    )

    unclosed = make_raw_kline(
        open_time=now - 1000,
        close_time=now + 10000,
    )

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen",
        lambda *args, **kwargs: fake_response([
            closed,
            unclosed,
        ]),
    )

    result = provider.fetch_klines("BTCUSDT")

    assert result["status"] == "success"
    assert result["count"] == 1


def test_fetch_klines_deduplicates_and_sorts(monkeypatch):
    provider = BinanceKlineProvider()

    now = int(time.time() * 1000)

    first = make_raw_kline(
        open_time=now - 180000,
        close_time=now - 120001,
    )

    second = make_raw_kline(
        open_time=now - 120000,
        close_time=now - 60001,
        close="106",
    )

    duplicate = make_raw_kline(
        open_time=now - 120000,
        close_time=now - 60001,
        close="107",
    )

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen",
        lambda *args, **kwargs: fake_response([
            second,
            duplicate,
            first,
        ]),
    )

    result = provider.fetch_klines("BTCUSDT")

    assert result["count"] == 2
    assert result["data"][0]["open_time"] < result["data"][1]["open_time"]
    assert result["data"][1]["close"] == 107


def test_fetch_klines_handles_network_error(monkeypatch):
    def failed_request(*args, **kwargs):
        raise TimeoutError("网络超时")

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen",
        failed_request,
    )

    provider = BinanceKlineProvider()

    result = provider.fetch_klines("BTCUSDT")

    assert result["status"] == "error"
    assert result["data"] == []


def test_fetch_klines_rejects_non_list_response(monkeypatch):
    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen",
        lambda *args, **kwargs: fake_response({"error": "bad"}),
    )

    provider = BinanceKlineProvider()

    result = provider.fetch_klines("BTCUSDT")

    assert result["status"] == "error"


def test_fetch_and_cache(monkeypatch):
    cache = MarketDataCache()
    provider = BinanceKlineProvider(cache=cache)

    raw = make_raw_kline()

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen",
        lambda *args, **kwargs: fake_response([raw]),
    )

    result = provider.fetch_and_cache("BTCUSDT")

    assert result["status"] == "success"

    cached = cache.get_klines("BTCUSDT")

    assert len(cached) == 1
    assert cached[0]["close"] == 105
    assert cached[0]["interval"] == "5m"


def test_failed_fetch_does_not_update_cache(monkeypatch):
    cache = MarketDataCache()
    provider = BinanceKlineProvider(cache=cache)

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            TimeoutError("网络超时")
        ),
    )

    result = provider.fetch_and_cache("BTCUSDT")

    assert result["status"] == "error"
    assert cache.get_klines("BTCUSDT") == []


def test_fetch_and_cache_multiple_klines(monkeypatch):
    cache = MarketDataCache(max_klines=10)
    provider = BinanceKlineProvider(cache=cache)

    now = int(time.time() * 1000)

    raw_data = [
        make_raw_kline(
            open_time=now - 180000,
            close_time=now - 120001,
        ),
        make_raw_kline(
            open_time=now - 120000,
            close_time=now - 60001,
        ),
    ]

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen",
        lambda *args, **kwargs: fake_response(raw_data),
    )

    result = provider.fetch_and_cache("BTCUSDT")

    assert result["status"] == "success"
    assert len(cache.get_klines("BTCUSDT")) == 2
