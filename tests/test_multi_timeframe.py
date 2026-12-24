"""多时间周期趋势融合测试。"""

import time

from backend.strategy.multi_timeframe import analyze_multi_timeframe


def make_klines(interval_ms, direction="bullish", count=60, end_time=None):
    if end_time is None:
        end_time = int(time.time() * 1000) - 1000
    rows = []
    for index in range(count):
        close_time = end_time - (count - index - 1) * interval_ms
        price = 100 + index if direction == "bullish" else 200 - index
        rows.append({
            "open_time": close_time - interval_ms + 1,
            "close_time": close_time,
            "open": price,
            "high": price + 1,
            "low": price - 1,
            "close": price,
            "volume": 1000,
        })
    return rows


def test_multi_timeframe_accepts_aligned_closed_trends():
    now = int(time.time() * 1000)
    base = make_klines(5 * 60_000, end_time=now - 1000)
    higher = make_klines(15 * 60_000, end_time=base[-1]["close_time"])
    result = analyze_multi_timeframe(
        "5m", base, {"15m": higher}, current_time=now,
    )
    assert result["status"] == "success"
    assert result["direction"] == "bullish"
    assert result["timeframes"]["15m"]["direction"] == "bullish"


def test_multi_timeframe_holds_on_direction_conflict():
    now = int(time.time() * 1000)
    base = make_klines(5 * 60_000, end_time=now - 1000)
    higher = make_klines(
        15 * 60_000, direction="bearish",
        end_time=base[-1]["close_time"],
    )
    result = analyze_multi_timeframe(
        "5m", base, {"15m": higher}, current_time=now,
    )
    assert result["status"] == "hold"
    assert "冲突" in result["reason"]


def test_multi_timeframe_rejects_future_higher_timeframe_data():
    now = int(time.time() * 1000)
    base = make_klines(5 * 60_000, end_time=now - 60_000)
    higher = make_klines(15 * 60_000, end_time=now - 1000)
    result = analyze_multi_timeframe(
        "5m", base, {"15m": higher}, current_time=now,
    )
    assert result["status"] == "hold"
    assert "时间错位" in result["reason"]


def test_multi_timeframe_rejects_missing_or_lower_confirmation_period():
    now = int(time.time() * 1000)
    base = make_klines(5 * 60_000, end_time=now - 1000)
    assert analyze_multi_timeframe(
        "5m", base, {}, current_time=now,
    )["status"] == "hold"
    assert analyze_multi_timeframe(
        "5m", base,
        {"1m": make_klines(60_000, end_time=base[-1]["close_time"])},
        current_time=now,
    )["status"] == "hold"
