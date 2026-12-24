"""多时间周期趋势融合测试。"""

import time

from backend.strategy.multi_timeframe import analyze_multi_timeframe


def make_klines(interval_ms, direction="bullish", count=60, end_time=None):
    if end_time is None:
        now = int(time.time() * 1000)
        end_time = (now // interval_ms) * interval_ms - 1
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
    base_interval = 5 * 60_000
    higher_interval = 15 * 60_000
    base_end = (now // base_interval) * base_interval - 1
    higher_end = ((base_end + 1) // higher_interval) * higher_interval - 1
    base = make_klines(base_interval, end_time=base_end)
    higher = make_klines(higher_interval, end_time=higher_end)
    result = analyze_multi_timeframe(
        "5m", base, {"15m": higher}, current_time=now,
    )
    assert result["status"] == "success"
    assert result["direction"] == "bullish"
    assert result["timeframes"]["15m"]["direction"] == "bullish"


def test_multi_timeframe_holds_on_direction_conflict():
    now = int(time.time() * 1000)
    base_interval = 5 * 60_000
    higher_interval = 15 * 60_000
    base_end = (now // base_interval) * base_interval - 1
    higher_end = ((base_end + 1) // higher_interval) * higher_interval - 1
    base = make_klines(base_interval, end_time=base_end)
    higher = make_klines(
        higher_interval, direction="bearish", end_time=higher_end,
    )
    result = analyze_multi_timeframe(
        "5m", base, {"15m": higher}, current_time=now,
    )
    assert result["status"] == "hold"
    assert "冲突" in result["reason"]


def test_multi_timeframe_rejects_future_higher_timeframe_data():
    now = int(time.time() * 1000)
    base_interval = 5 * 60_000
    higher_interval = 15 * 60_000
    boundary = (now // higher_interval) * higher_interval
    base_end = boundary - base_interval - 1
    higher_end = boundary - 1
    base = make_klines(base_interval, end_time=base_end)
    higher = make_klines(higher_interval, end_time=higher_end)
    result = analyze_multi_timeframe(
        "5m", base, {"15m": higher}, current_time=now,
    )
    assert result["status"] == "hold"
    assert "时间错位" in result["reason"]


def test_multi_timeframe_rejects_missing_or_lower_confirmation_period():
    now = int(time.time() * 1000)
    base_interval = 5 * 60_000
    base_end = (now // base_interval) * base_interval - 1
    base = make_klines(base_interval, end_time=base_end)
    assert analyze_multi_timeframe(
        "5m", base, {}, current_time=now,
    )["status"] == "hold"
    assert analyze_multi_timeframe(
        "5m", base,
        {"1m": make_klines(60_000, end_time=(base[-1]["close_time"] // 60_000) * 60_000 - 1)},
        current_time=now,
    )["status"] == "hold"
