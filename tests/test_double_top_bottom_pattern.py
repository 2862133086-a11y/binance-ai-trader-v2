import pytest

from backend.strategy.double_top_bottom_pattern import analyze_double_top_bottom


def _series(bottom=False, breakout=True, volume=240):
    base = 94.0 if bottom else 106.0
    points = ([90.0, 97.0, 90.0] if bottom else [110.0, 103.0, 110.0])
    values = [base] * 40
    for index, value in zip((10, 17, 24), points):
        values[index] = value
    candles = []
    for close in values:
        candles.append({
            "open": close, "high": close + 0.2, "low": close - 0.2,
            "close": close, "volume": 100.0,
        })
    close = ((101.0 if bottom else 99.0) if breakout else base)
    candles.append({
        "open": base, "high": max(base + 0.2, close + 0.2),
        "low": min(base - 0.2, close - 0.2), "close": close, "volume": volume,
    })
    return candles


def test_double_top_breakdown_is_research_only():
    result = analyze_double_top_bottom(_series())
    assert result["status"] == "confirmed"
    assert result["pattern"] == "double_top"
    assert result["signal"] == "bearish_breakdown"
    assert result["executable_signal"] is False
    assert result["lookahead_safe"] is True


def test_double_bottom_breakout_is_research_only():
    result = analyze_double_top_bottom(_series(bottom=True))
    assert result["status"] == "confirmed"
    assert result["pattern"] == "double_bottom"
    assert result["signal"] == "bullish_breakout"


def test_double_pattern_without_breakout_remains_forming():
    assert analyze_double_top_bottom(_series(breakout=False))["status"] == "forming"


def test_double_pattern_without_volume_is_unconfirmed():
    result = analyze_double_top_bottom(_series(volume=100))
    assert result["status"] == "unconfirmed"
    assert result["signal"] == "none"


def test_double_pattern_warmup_and_invalid_data():
    assert analyze_double_top_bottom(_series()[:10])["status"] == "warmup"
    candles = _series()
    candles[-1]["high"] = 1
    with pytest.raises(ValueError):
        analyze_double_top_bottom(candles)
    with pytest.raises(ValueError):
        analyze_double_top_bottom(_series(), pivot_radius=0)


def test_breakout_candle_does_not_change_double_pivot_structure():
    candles = _series()
    first = analyze_double_top_bottom(candles)
    altered = [dict(c) for c in candles]
    altered[-1]["high"] += 100
    second = analyze_double_top_bottom(altered)
    assert first["structure_id"] == second["structure_id"]
    assert first["neckline"] == second["neckline"]
