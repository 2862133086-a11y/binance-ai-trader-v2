import pytest

from backend.strategy.head_shoulders_pattern import analyze_head_shoulders_breakout


def _series(inverse=False, breakout=True, volume=240):
    candles = []
    values = ([94.0] * 40) if inverse else ([106.0] * 40)
    points = [110, 103, 115, 103, 110]
    if inverse:
        points = [90, 97, 85, 97, 90]
    for index, value in zip((8, 13, 18, 23, 28), points):
        values[index] = float(value)
    for index, close in enumerate(values):
        candles.append({
            "open": close, "high": close + 0.2, "low": close - 0.2,
            "close": close, "volume": 100.0,
        })
    close = (101.0 if inverse else 99.0) if breakout else (94.0 if inverse else 106.0)
    candles.append({
        "open": (94.0 if inverse else 106.0),
        "high": max((94.2 if inverse else 106.2), close + 0.2),
        "low": min((93.8 if inverse else 105.8), close - 0.2),
        "close": close, "volume": volume,
    })
    return candles


def test_head_and_shoulders_top_breakdown_is_research_only():
    result = analyze_head_shoulders_breakout(_series())
    assert result["status"] == "confirmed"
    assert result["pattern"] == "head_and_shoulders_top"
    assert result["signal"] == "bearish_breakdown"
    assert result["executable_signal"] is False
    assert result["lookahead_safe"] is True


def test_inverse_head_and_shoulders_breakout_is_research_only():
    result = analyze_head_shoulders_breakout(_series(inverse=True))
    assert result["status"] == "confirmed"
    assert result["pattern"] == "inverse_head_and_shoulders"
    assert result["signal"] == "bullish_breakout"


def test_head_shoulders_without_neckline_break_remains_forming():
    result = analyze_head_shoulders_breakout(_series(breakout=False))
    assert result["status"] == "forming"
    assert result["signal"] == "none"


def test_head_shoulders_breakout_without_volume_is_unconfirmed():
    result = analyze_head_shoulders_breakout(_series(volume=100))
    assert result["status"] == "unconfirmed"
    assert result["signal"] == "none"


def test_head_shoulders_warmup_and_invalid_data():
    assert analyze_head_shoulders_breakout(_series()[:10])["status"] == "warmup"
    candles = _series()
    candles[-1]["high"] = 1
    with pytest.raises(ValueError):
        analyze_head_shoulders_breakout(candles)
    with pytest.raises(ValueError):
        analyze_head_shoulders_breakout(_series(), pivot_radius=0)


def test_breakout_candle_does_not_change_confirmed_pivot_structure():
    candles = _series()
    first = analyze_head_shoulders_breakout(candles)
    altered = [dict(c) for c in candles]
    altered[-1]["high"] += 100
    second = analyze_head_shoulders_breakout(altered)
    assert first["structure_id"] == second["structure_id"]
    assert first["neckline_points"] == second["neckline_points"]
