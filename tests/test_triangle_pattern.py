import pytest

from backend.strategy.triangle_pattern import analyze_triangle_breakout


def _triangle(direction=None, volume=240):
    candles = []
    # Stable ATR warm-up history.
    for _ in range(20):
        candles.append({
            "open": 100.0, "high": 101.0, "low": 99.0,
            "close": 100.0, "volume": 100.0,
        })
    # Converging boundaries: falling highs and rising lows.
    for index in range(20):
        upper = 110.0 - index * 0.25
        lower = 90.0 + index * 0.25
        close = (upper + lower) / 2
        candles.append({
            "open": close, "high": upper, "low": lower,
            "close": close, "volume": 100.0,
        })
    upper = 110.0 - 19 * 0.25
    lower = 90.0 + 19 * 0.25
    close = (upper + lower) / 2
    if direction == "bullish":
        close = upper + 1.0
    elif direction == "bearish":
        close = lower - 1.0
    candles.append({
        "open": (upper + lower) / 2,
        "high": max((upper + lower) / 2, close) + 0.1,
        "low": min((upper + lower) / 2, close) - 0.1,
        "close": close, "volume": volume,
    })
    return candles


def test_symmetrical_triangle_bullish_breakout_is_research_only():
    result = analyze_triangle_breakout(_triangle("bullish"))
    assert result["status"] == "confirmed"
    assert result["pattern"] == "symmetrical_triangle"
    assert result["signal"] == "bullish_breakout"
    assert result["lookahead_safe"] is True
    assert result["executable_signal"] is False


def test_symmetrical_triangle_bearish_breakout_is_detected():
    result = analyze_triangle_breakout(_triangle("bearish"))
    assert result["status"] == "confirmed"
    assert result["signal"] == "bearish_breakout"


def test_triangle_without_close_breakout_remains_forming():
    result = analyze_triangle_breakout(_triangle())
    assert result["status"] == "forming"
    assert result["signal"] == "none"


def test_triangle_without_relative_volume_is_unconfirmed():
    result = analyze_triangle_breakout(_triangle("bullish", volume=100))
    assert result["status"] == "unconfirmed"
    assert result["signal"] == "none"


def test_triangle_rejects_invalid_data_and_parameters():
    candles = _triangle("bullish")
    candles[-1]["high"] = 1
    with pytest.raises(ValueError):
        analyze_triangle_breakout(candles)
    with pytest.raises(ValueError):
        analyze_triangle_breakout(_triangle(), window_bars=2)


def test_triangle_warmup_does_not_emit_signal():
    result = analyze_triangle_breakout(_triangle()[:10])
    assert result["status"] == "warmup"
    assert result["signal"] == "none"


def test_triangle_uses_only_pre_breakout_window_for_boundaries():
    candles = _triangle("bullish")
    first = analyze_triangle_breakout(candles)
    altered_breakout = [dict(candle) for candle in candles]
    altered_breakout[-1]["high"] = altered_breakout[-1]["close"] + 50
    second = analyze_triangle_breakout(altered_breakout)
    assert first["upper_boundary"] == second["upper_boundary"]
    assert first["lower_boundary"] == second["lower_boundary"]
