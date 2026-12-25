import pytest

from backend.strategy.flag_pattern import analyze_flag_breakout


def _flag(direction=1, breakout=True, breakout_volume=240):
    candles = []
    price = 100.0
    # Stable ATR baseline.
    for _ in range(20):
        candles.append({"open": price, "high": price + 1, "low": price - 1, "close": price, "volume": 100})
    # Impulse leg.
    for _ in range(12):
        next_price = price + direction * 1.8
        candles.append({
            "open": price,
            "high": max(price, next_price) + 0.25,
            "low": min(price, next_price) - 0.25,
            "close": next_price,
            "volume": 180,
        })
        price = next_price
    # Shallow counter-trend / sideways flag.
    for _ in range(8):
        next_price = price - direction * 0.12
        candles.append({
            "open": price,
            "high": max(price, next_price) + 0.18,
            "low": min(price, next_price) - 0.18,
            "close": next_price,
            "volume": 75,
        })
        price = next_price
    flag_high = max(c["high"] for c in candles[-8:])
    flag_low = min(c["low"] for c in candles[-8:])
    if direction > 0:
        close = flag_high + (0.8 if breakout else -0.1)
    else:
        close = flag_low - (0.8 if breakout else -0.1)
    candles.append({
        "open": price,
        "high": max(price, close) + 0.1,
        "low": min(price, close) - 0.1,
        "close": close,
        "volume": breakout_volume,
    })
    return candles


def test_bull_flag_requires_confirmed_close_and_relative_volume():
    result = analyze_flag_breakout(_flag())
    assert result["status"] == "confirmed"
    assert result["pattern"] == "bull_flag"
    assert result["signal"] == "bullish_breakout"
    assert result["lookahead_safe"] is True
    assert result["executable_signal"] is False


def test_bear_flag_breakout_is_detected():
    result = analyze_flag_breakout(_flag(direction=-1))
    assert result["status"] == "confirmed"
    assert result["pattern"] == "bear_flag"
    assert result["signal"] == "bearish_breakout"


def test_flag_without_close_breakout_remains_forming():
    result = analyze_flag_breakout(_flag(breakout=False))
    assert result["status"] == "forming"
    assert result["signal"] == "none"


def test_flag_without_volume_confirmation_is_not_confirmed():
    result = analyze_flag_breakout(_flag(breakout_volume=80))
    assert result["status"] == "unconfirmed"
    assert result["signal"] == "none"


def test_flag_rejects_invalid_ohlcv_and_parameters():
    candles = _flag()
    candles[-1]["volume"] = -1
    with pytest.raises(ValueError):
        analyze_flag_breakout(candles)
    with pytest.raises(ValueError):
        analyze_flag_breakout(_flag(), flag_bars=1)


def test_flag_warmup_never_emits_signal():
    result = analyze_flag_breakout(_flag()[:10])
    assert result["status"] == "warmup"
    assert result["signal"] == "none"
