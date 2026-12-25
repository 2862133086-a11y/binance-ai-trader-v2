"""现货/永续跨来源时间戳和基差异常测试。"""

import pytest

from backend.market_data.cross_source_monitor import (
    CrossSourcePriceGuard,
    compare_cross_source_quotes,
)


def quote(symbol, price, timestamp):
    return {"symbol": symbol, "price": price, "timestamp_ms": timestamp}


def test_cross_source_monitor_reports_basis_and_timestamp_skew():
    result = compare_cross_source_quotes(
        quote("BTCUSDT", 100, 10_000),
        quote("BTCUSDT", 100.2, 10_250),
    )
    assert result["status"] == "success"
    assert result["source_timestamp_skew_ms"] == 250
    assert result["basis_bps"] == pytest.approx(20)


def test_cross_source_monitor_fails_stale_sources_and_flags_basis():
    result = compare_cross_source_quotes(
        quote("BTCUSDT", 100, 10_000),
        quote("BTCUSDT", 106, 25_000),
    )
    assert result["status"] == "stale"
    assert "source_timestamp_skew" in result["alerts"]
    assert "basis_deviation" in result["alerts"]


def test_cross_source_monitor_rejects_symbol_and_timestamp_mismatch():
    with pytest.raises(ValueError, match="不匹配"):
        compare_cross_source_quotes(
            quote("BTCUSDT", 100, 10_000),
            quote("ETHUSDT", 100, 10_000),
        )
    with pytest.raises(ValueError, match="时间戳无效"):
        compare_cross_source_quotes(
            quote("BTCUSDT", 100, 10_000),
            quote("BTCUSDT", 100, True),
        )


def test_cross_source_monitor_rejects_malformed_symbols_and_numeric_overflow():
    with pytest.raises(ValueError, match="交易对无效"):
        compare_cross_source_quotes(
            quote("BTC/USDT", 100, 10_000),
            quote("BTCUSDT", 100, 10_000),
        )
    with pytest.raises(ValueError, match="价格必须是正有限数"):
        compare_cross_source_quotes(
            quote("BTCUSDT", 10 ** 10_000, 10_000),
            quote("BTCUSDT", 100, 10_000),
        )



def test_cross_source_price_guard_allows_fresh_aligned_quotes():
    now_ms = 20_000
    guard = CrossSourcePriceGuard(clock=lambda: now_ms)
    result = guard.check(
        quote("BTCUSDT", 100, 19_500),
        quote("BTCUSDT", 100.2, 19_750),
    )
    assert result["allowed"] is True
    assert result["quote_age_ms"] == {"spot": 500, "perpetual": 250}


def test_cross_source_price_guard_blocks_basis_deviation_and_stale_quotes():
    now_ms = 20_000
    guard = CrossSourcePriceGuard(clock=lambda: now_ms)
    deviation = guard.check(
        quote("BTCUSDT", 100, 19_500),
        quote("BTCUSDT", 106, 19_750),
    )
    assert deviation["allowed"] is False
    assert "基差偏离" in deviation["reason"]

    stale = guard.check(
        quote("BTCUSDT", 100, 10_000),
        quote("BTCUSDT", 100, 10_250),
    )
    assert stale["allowed"] is False
    assert "过期" in stale["reason"]


def test_cross_source_price_guard_rejects_future_timestamps_and_invalid_clock():
    guard = CrossSourcePriceGuard(clock=lambda: 20_000)
    future = guard.check(
        quote("BTCUSDT", 100, 20_001),
        quote("BTCUSDT", 100, 20_000),
    )
    assert future["allowed"] is False
    assert "未来" in future["reason"]

    invalid_clock = guard.check(
        quote("BTCUSDT", 100, 20_000),
        quote("BTCUSDT", 100, 20_000),
        now_ms=True,
    )
    assert invalid_clock["allowed"] is False


def test_cross_source_price_guard_validates_limits():
    with pytest.raises(ValueError, match="max_quote_age_ms"):
        CrossSourcePriceGuard(max_quote_age_ms=0)
