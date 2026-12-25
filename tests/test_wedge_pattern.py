import pytest

from backend.strategy.wedge_pattern import analyze_wedge_breakout


def _wedge(kind="rising", breakout=None, volume=240):
    candles = []
    for _ in range(20):
        candles.append({
            "open": 100.0, "high": 101.0, "low": 99.0,
            "close": 100.0, "volume": 100.0,
        })
    for index in range(20):
        if kind == "rising":
            upper = 102.0 + index * 0.10
            lower = 98.0 + index * 0.18
        else:
            upper = 102.0 - index * 0.18
            lower = 98.0 - index * 0.10
        close = (upper + lower) / 2
        candles.append({
            "open": close, "high": upper, "low": lower,
            "close": close, "volume": 100.0,
        })
    upper = 102.0 + 19 * (0.10 if kind == "rising" else -0.18)
    lower = 98.0 + 19 * (0.18 if kind == "rising" else -0.10)
    close = (upper + lower) / 2
    if breakout == "bullish":
        close = upper + 1.5
    elif breakout == "bearish":
        close = lower - 1.5
    candles.append({
        "open": (upper + lower) / 2,
        "high": max((upper + lower) / 2, close) + 0.1,
        "low": min((upper + lower) / 2, close) - 0.1,
        "close": close, "volume": volume,
    })
    return candles


def test_rising_wedge_is_detected_as_research_only():
    result = analyze_wedge_breakout(_wedge("rising", "bearish"))
    assert result["status"] == "confirmed"
    assert result["pattern"] == "rising_wedge"
    assert result["signal"] == "bearish_breakdown"
    assert result["executable_signal"] is False
    assert result["lookahead_safe"] is True


def test_falling_wedge_is_detected_as_research_only():
    result = analyze_wedge_breakout(_wedge("falling", "bullish"))
    assert result["status"] == "confirmed"
    assert result["pattern"] == "falling_wedge"
    assert result["signal"] == "bullish_breakout"


def test_wedge_without_breakout_remains_forming():
    result = analyze_wedge_breakout(_wedge())
    assert result["status"] == "forming"
    assert result["signal"] == "none"


def test_wedge_without_volume_confirmation_is_unconfirmed():
    result = analyze_wedge_breakout(_wedge("rising", "bearish", volume=100))
    assert result["status"] == "unconfirmed"
    assert result["signal"] == "none"


def test_wedge_warmup_invalid_input_and_parameters():
    assert analyze_wedge_breakout(_wedge()[:10])["status"] == "warmup"
    candles = _wedge("rising", "bearish")
    candles[-1]["high"] = 1
    with pytest.raises(ValueError):
        analyze_wedge_breakout(candles)
    with pytest.raises(ValueError):
        analyze_wedge_breakout(_wedge(), window_bars=3)


def test_wedge_boundary_fit_excludes_breakout_candle():
    candles = _wedge("rising", "bearish")
    first = analyze_wedge_breakout(candles)
    altered = [dict(c) for c in candles]
    altered[-1]["high"] += 100
    second = analyze_wedge_breakout(altered)
    assert first["upper_boundary"] == second["upper_boundary"]
    assert first["lower_boundary"] == second["lower_boundary"]
