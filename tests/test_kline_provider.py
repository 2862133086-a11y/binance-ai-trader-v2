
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


INTERVAL_MS = {
    "1m": 60_000,
    "5m": 300_000,
}


def aligned_open_time(interval="5m", periods_ago=2):
    """生成符合 UTC 周期边界的历史开盘时间。"""
    duration = INTERVAL_MS[interval]
    now = int(time.time() * 1000)

    return (now // duration - periods_ago) * duration


def make_raw_kline(
    open_time=None,
    close_time=None,
    interval="5m",
    open_price="100",
    high="110",
    low="90",
    close="105",
    volume="1000",
):
    duration = INTERVAL_MS[interval]

    if open_time is None:
        open_time = aligned_open_time(interval)

    if close_time is None:
        close_time = open_time + duration - 1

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
    assert result["quote_volume"] == 100000
    assert result["taker_buy_base_volume"] == 500
    assert result["taker_buy_quote_volume"] == 50000


def test_parse_kline_rejects_invalid_quote_volume():
    negative = make_raw_kline()
    negative[7] = "-1"
    non_finite = make_raw_kline()
    non_finite[7] = "nan"
    boolean_value = make_raw_kline()
    boolean_value[7] = True
    for raw in (negative, non_finite, boolean_value):
        assert BinanceKlineProvider._parse_kline(raw) is None


def test_parse_kline_rejects_invalid_taker_buy_volume():
    negative = make_raw_kline()
    negative[9] = "-1"
    above_total = make_raw_kline()
    above_total[9] = "1001"
    non_finite = make_raw_kline()
    non_finite[9] = "nan"
    boolean_value = make_raw_kline()
    boolean_value[9] = True

    for raw in (negative, above_total, non_finite, boolean_value):
        assert BinanceKlineProvider._parse_kline(raw) is None


def test_parse_kline_rejects_invalid_taker_buy_quote_volume():
    negative = make_raw_kline()
    negative[10] = "-1"
    above_total = make_raw_kline()
    above_total[10] = "100001"
    non_finite = make_raw_kline()
    non_finite[10] = "nan"
    boolean_value = make_raw_kline()
    boolean_value[10] = True

    for raw in (negative, above_total, non_finite, boolean_value):
        assert BinanceKlineProvider._parse_kline(raw) is None


def test_parse_kline_without_taker_volume_keeps_legacy_compatibility():
    raw = make_raw_kline()[:7]
    result = BinanceKlineProvider._parse_kline(raw)
    assert result is not None
    assert result["quote_volume"] is None
    assert result["taker_buy_base_volume"] is None
    assert result["taker_buy_quote_volume"] is None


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
    duration = INTERVAL_MS["5m"]

    closed = make_raw_kline(
        open_time=(now // duration - 1) * duration,
    )

    unclosed_open_time = (now // duration) * duration

    unclosed = make_raw_kline(
        open_time=unclosed_open_time,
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


def test_fetch_klines_rejects_duplicate_timestamps(monkeypatch):
    """重复开盘时间不能通过自动去重掩盖。"""
    provider = BinanceKlineProvider()

    open_time = aligned_open_time("5m")

    first = make_raw_kline(open_time=open_time)

    duplicate = make_raw_kline(
        open_time=open_time,
        close="107",
    )

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen",
        lambda *args, **kwargs: fake_response([
            first,
            duplicate,
        ]),
    )

    result = provider.fetch_klines("BTCUSDT")

    assert result["status"] == "error"
    assert result["data"] == []


def test_fetch_klines_rejects_out_of_order_data(monkeypatch):
    """时间倒退的数据不能在检查前被排序掩盖。"""
    provider = BinanceKlineProvider()

    first_time = aligned_open_time("5m", periods_ago=3)

    first = make_raw_kline(open_time=first_time)

    second = make_raw_kline(
        open_time=first_time + INTERVAL_MS["5m"],
    )

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen",
        lambda *args, **kwargs: fake_response([
            second,
            first,
        ]),
    )

    result = provider.fetch_klines("BTCUSDT")

    assert result["status"] == "error"
    assert result["data"] == []


def test_fetch_klines_rejects_missing_kline(monkeypatch):
    """缺失中间周期时应拒绝整批数据。"""
    provider = BinanceKlineProvider()

    first_time = aligned_open_time("5m", periods_ago=4)

    first = make_raw_kline(open_time=first_time)

    third = make_raw_kline(
        open_time=first_time + 2 * INTERVAL_MS["5m"],
    )

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen",
        lambda *args, **kwargs: fake_response([
            first,
            third,
        ]),
    )

    result = provider.fetch_klines("BTCUSDT")

    assert result["status"] == "error"
    assert result["data"] == []


def test_fetch_klines_rejects_irregular_interval(monkeypatch):
    """不符合周期边界的 K 线应被拒绝。"""
    provider = BinanceKlineProvider()

    first_time = aligned_open_time("5m", periods_ago=3)

    first = make_raw_kline(open_time=first_time)

    irregular = make_raw_kline(
        open_time=first_time + INTERVAL_MS["5m"] + 1,
    )

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen",
        lambda *args, **kwargs: fake_response([
            first,
            irregular,
        ]),
    )

    result = provider.fetch_klines("BTCUSDT")

    assert result["status"] == "error"
    assert result["data"] == []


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

    first_time = aligned_open_time("5m", periods_ago=3)

    raw_data = [
        make_raw_kline(open_time=first_time),
        make_raw_kline(
            open_time=first_time + INTERVAL_MS["5m"],
        ),
    ]

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen",
        lambda *args, **kwargs: fake_response(raw_data),
    )

    result = provider.fetch_and_cache("BTCUSDT")

    assert result["status"] == "success"
    assert len(cache.get_klines("BTCUSDT")) == 2


def test_repeated_fetch_does_not_duplicate_cached_klines(monkeypatch):
    """重复获取同一批 K 线，不应增加重复记录。"""
    cache = MarketDataCache()
    provider = BinanceKlineProvider(cache=cache)

    raw = make_raw_kline()

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen",
        lambda *args, **kwargs: fake_response([raw]),
    )

    first = provider.fetch_and_cache(
        "BTCUSDT",
        interval="5m",
    )

    second = provider.fetch_and_cache(
        "BTCUSDT",
        interval="5m",
    )

    result = cache.get_klines(
        "BTCUSDT",
        interval="5m",
    )

    assert first["status"] == "success"
    assert second["status"] == "success"
    assert len(result) == 1
    assert result[0]["open_time"] == raw[0]


def test_provider_keeps_different_intervals_separate(monkeypatch):
    """Provider 获取不同周期时，缓存不能混合数据。"""
    cache = MarketDataCache()
    provider = BinanceKlineProvider(cache=cache)

    common_time = aligned_open_time("5m", periods_ago=3)

    raw_1m = make_raw_kline(
        open_time=common_time,
        interval="1m",
        close="105",
    )

    raw_5m = make_raw_kline(
        open_time=common_time,
        interval="5m",
        close="110",
    )

    def fake_urlopen(request, **kwargs):
        if "interval=1m" in request.full_url:
            return fake_response([raw_1m])

        if "interval=5m" in request.full_url:
            return fake_response([raw_5m])

        raise AssertionError("请求了未预期的 K 线周期")

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen",
        fake_urlopen,
    )

    result_1m = provider.fetch_and_cache(
        "BTCUSDT",
        interval="1m",
    )

    result_5m = provider.fetch_and_cache(
        "BTCUSDT",
        interval="5m",
    )

    cached_1m = cache.get_klines(
        "BTCUSDT",
        interval="1m",
    )

    cached_5m = cache.get_klines(
        "BTCUSDT",
        interval="5m",
    )

    assert result_1m["status"] == "success"
    assert result_5m["status"] == "success"

    assert len(cached_1m) == 1
    assert len(cached_5m) == 1

    assert cached_1m[0]["close"] == 105
    assert cached_5m[0]["close"] == 110



def test_fetch_klines_rejects_future_open_time_even_if_unclosed(monkeypatch):
    provider = BinanceKlineProvider()
    duration = INTERVAL_MS["5m"]
    future_open_time = (
        int(time.time() * 1000) // duration + 1
    ) * duration
    future = make_raw_kline(open_time=future_open_time)

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen",
        lambda *args, **kwargs: fake_response([future]),
    )

    result = provider.fetch_klines("BTCUSDT")

    assert result["status"] == "error"
    assert "未来" in result["message"]
    assert result["data"] == []


def test_fetch_klines_rejects_malformed_unclosed_kline(monkeypatch):
    provider = BinanceKlineProvider()
    duration = INTERVAL_MS["5m"]
    current_open_time = (
        int(time.time() * 1000) // duration
    ) * duration
    malformed = make_raw_kline(
        open_time=current_open_time,
        close_time=current_open_time + duration,
    )

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen",
        lambda *args, **kwargs: fake_response([malformed]),
    )

    result = provider.fetch_klines("BTCUSDT")

    assert result["status"] == "error"
    assert "时间跨度" in result["message"]
    assert result["data"] == []


def test_fetch_klines_rejects_duplicate_unclosed_candle(monkeypatch):
    provider = BinanceKlineProvider()
    duration = INTERVAL_MS["5m"]
    current_open_time = (
        int(time.time() * 1000) // duration
    ) * duration
    first = make_raw_kline(open_time=current_open_time)
    duplicate = make_raw_kline(
        open_time=current_open_time,
        close="106",
    )

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen",
        lambda *args, **kwargs: fake_response([first, duplicate]),
    )

    result = provider.fetch_klines("BTCUSDT")

    assert result["status"] == "error"
    assert "重复" in result["message"]
    assert result["data"] == []



@pytest.mark.parametrize("field_index", [0, 1, 2, 3, 4, 5, 6])
def test_parse_kline_rejects_boolean_raw_fields(field_index):
    raw = make_raw_kline()
    raw[field_index] = True

    assert BinanceKlineProvider._parse_kline(raw) is None



def test_fetch_klines_accepts_valid_time_range_parameters(monkeypatch):
    provider = BinanceKlineProvider()
    open_time = aligned_open_time("5m")
    raw = make_raw_kline(open_time=open_time)
    requested = {}

    def fake_urlopen(request, **kwargs):
        from urllib.parse import parse_qs, urlparse
        requested.update(parse_qs(urlparse(request.full_url).query))
        return fake_response([raw])

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen", fake_urlopen,
    )
    result = provider.fetch_klines(
        "BTCUSDT", "5m", 10,
        start_time_ms=open_time,
        end_time_ms=open_time + INTERVAL_MS["5m"] - 1,
    )
    assert result["status"] == "success"
    assert requested["startTime"] == [str(open_time)]
    assert requested["endTime"] == [str(open_time + INTERVAL_MS["5m"] - 1)]


def test_fetch_klines_rejects_invalid_time_range_parameters():
    provider = BinanceKlineProvider()
    for kwargs in [
        {"start_time_ms": True},
        {"start_time_ms": -1},
        {"start_time_ms": 1.5},
        {"end_time_ms": False},
        {"end_time_ms": -1},
        {"start_time_ms": 200, "end_time_ms": 100},
    ]:
        with pytest.raises(ValueError):
            provider.fetch_klines("BTCUSDT", **kwargs)


def test_fetch_klines_range_paginates_and_checks_page_boundaries(monkeypatch):
    provider = BinanceKlineProvider()
    duration = INTERVAL_MS["5m"]
    first_open = aligned_open_time("5m", periods_ago=5)
    raw_pages = {
        first_open: [make_raw_kline(open_time=first_open)],
        first_open + duration: [
            make_raw_kline(open_time=first_open + duration, close="106"),
        ],
    }
    requested_cursors = []

    def fake_urlopen(request, **kwargs):
        from urllib.parse import parse_qs, urlparse
        query = parse_qs(urlparse(request.full_url).query)
        cursor = int(query["startTime"][0])
        requested_cursors.append(cursor)
        return fake_response(raw_pages.get(cursor, []))

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen", fake_urlopen,
    )
    result = provider.fetch_klines_range(
        "BTCUSDT", "5m", first_open,
        first_open + 2 * duration - 1,
        limit=1, max_pages=3,
    )
    assert result["status"] == "success"
    assert result["count"] == 2
    assert result["pages"] == 2
    assert requested_cursors == [first_open, first_open + duration]


def test_fetch_klines_range_rejects_cross_page_gap(monkeypatch):
    provider = BinanceKlineProvider()
    duration = INTERVAL_MS["5m"]
    first_open = aligned_open_time("5m", periods_ago=6)

    def fake_urlopen(request, **kwargs):
        from urllib.parse import parse_qs, urlparse
        cursor = int(parse_qs(urlparse(request.full_url).query)["startTime"][0])
        if cursor == first_open:
            return fake_response([make_raw_kline(open_time=first_open)])
        return fake_response([
            make_raw_kline(open_time=first_open + 2 * duration),
        ])

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen", fake_urlopen,
    )
    result = provider.fetch_klines_range(
        "BTCUSDT", "5m", first_open,
        first_open + 2 * duration,
        limit=1,
    )
    assert result["status"] == "error"
    assert "跨页K线完整性检查失败" in result["message"]
    assert result["data"] == []


def test_fetch_klines_range_rejects_max_page_truncation(monkeypatch):
    provider = BinanceKlineProvider()
    duration = INTERVAL_MS["5m"]
    first_open = aligned_open_time("5m", periods_ago=6)

    monkeypatch.setattr(
        "backend.market_data.kline_provider.urlopen",
        lambda *args, **kwargs: fake_response([
            make_raw_kline(open_time=first_open),
        ]),
    )
    result = provider.fetch_klines_range(
        "BTCUSDT", "5m", first_open,
        first_open + 3 * duration,
        limit=1, max_pages=1,
    )
    assert result["status"] == "error"
    assert "最大分页次数" in result["message"]
    assert result["data"] == []


def test_monthly_pagination_cursor_handles_december_rollover():
    from datetime import datetime, timezone

    december = int(datetime(
        2025, 12, 1, tzinfo=timezone.utc,
    ).timestamp() * 1000)
    january = int(datetime(
        2026, 1, 1, tzinfo=timezone.utc,
    ).timestamp() * 1000)
    assert BinanceKlineProvider._next_kline_open_time(
        december, "1M",
    ) == january


def test_fetch_klines_retries_rate_limit_with_bounded_retry_after(monkeypatch):
    from email.message import Message
    from urllib.error import HTTPError

    provider = BinanceKlineProvider(max_retries=2)
    raw = make_raw_kline()
    calls = []
    delays = []

    def fake_urlopen(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            headers = Message()
            headers["Retry-After"] = "0"
            raise HTTPError(
                "https://fapi.binance.com/fapi/v1/klines",
                429, "rate limited", headers, None,
            )
        return fake_response([raw])

    monkeypatch.setattr("backend.market_data.kline_provider.urlopen", fake_urlopen)
    monkeypatch.setattr("backend.market_data.kline_provider.time.sleep", delays.append)

    result = provider.fetch_klines("BTCUSDT")
    assert result["status"] == "success"
    assert len(calls) == 2
    assert delays == []


def test_fetch_klines_does_not_retry_http_418_ban(monkeypatch):
    from urllib.error import HTTPError

    provider = BinanceKlineProvider(max_retries=3)
    calls = []

    def banned(*args, **kwargs):
        calls.append(1)
        raise HTTPError(
            "https://fapi.binance.com/fapi/v1/klines",
            418, "banned", None, None,
        )

    monkeypatch.setattr("backend.market_data.kline_provider.urlopen", banned)
    result = provider.fetch_klines("BTCUSDT")
    assert result["status"] == "error"
    assert "418" in result["message"]
    assert result["data"] == []
    assert len(calls) == 1


def test_fetch_klines_rejects_unbounded_retry_configuration():
    with pytest.raises(ValueError, match="max_retries"):
        BinanceKlineProvider(max_retries=6)
    with pytest.raises(ValueError, match="backoff_base_seconds"):
        BinanceKlineProvider(backoff_base_seconds=5.1)


def test_spot_kline_provider_uses_public_spot_endpoint(monkeypatch):
    from backend.market_data.kline_provider import BinanceSpotKlineProvider

    captured = {}

    def fake_request(request, **kwargs):
        captured["url"] = request.full_url
        return []

    monkeypatch.setattr(
        "backend.market_data.kline_provider.request_json",
        fake_request,
    )
    result = BinanceSpotKlineProvider().fetch_klines(
        "BTCUSDT", interval="1m", limit=10,
    )
    assert "https://api.binance.com/api/v3/klines" in captured["url"]
    assert result["status"] == "error"
