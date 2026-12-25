import pytest

from backend.strategy.box_pattern import analyze_box_breakout


def _box(direction=None, volume=240):
    candles = []
    for _ in range(20):
        candles.append({
            "open": 100.0, "high": 102.0, "low": 98.0,
            "close": 100.0, "volume": 100.0,
        })
    close = 100.0
    if direction == "bullish":
        close = 103.0
    elif direction == "bearish":
        close = 97.0
    candles.append({
        "open": 100.0, "high": max(102.0, close),
        "low": min(98.0, close), "close": close, "volume": volume,
    })
    return candles


def test_box_bullish_breakout_is_research_only():
    result = analyze_box_breakout(_box("bullish"))
    assert result["status"] == "confirmed"
    assert result["signal"] == "bullish_breakout"
    assert result["pattern"] == "horizontal_box"
    assert result["executable_signal"] is False
    assert result["lookahead_safe"] is True


def test_box_bearish_breakout_is_detected():
    result = analyze_box_breakout(_box("bearish"))
    assert result["status"] == "confirmed"
    assert result["signal"] == "bearish_breakout"


def test_box_without_breakout_remains_forming():
    result = analyze_box_breakout(_box())
    assert result["status"] == "forming"
    assert result["signal"] == "none"


def test_box_breakout_without_volume_is_unconfirmed():
    result = analyze_box_breakout(_box("bullish", volume=100))
    assert result["status"] == "unconfirmed"
    assert result["signal"] == "none"


def test_box_warmup_and_invalid_input():
    assert analyze_box_breakout(_box()[:10])["status"] == "warmup"
    candles = _box()
    candles[-1]["high"] = 1
    with pytest.raises(ValueError):
        analyze_box_breakout(candles)
    with pytest.raises(ValueError):
        analyze_box_breakout(_box(), window_bars=1)


def test_box_boundaries_exclude_breakout_candle():
    candles = _box("bullish")
    first = analyze_box_breakout(candles)
    altered = [dict(c) for c in candles]
    altered[-1]["high"] += 100
    second = analyze_box_breakout(altered)
    assert first["upper_boundary"] == second["upper_boundary"]
    assert first["lower_boundary"] == second["lower_boundary"]
