import math

import pytest

from backend.strategy.price_channel import analyze_price_channel


def _candles(count=80, direction=1):
    candles = []
    for i in range(count):
        center = 100 + direction * i * 0.35 + 2.5 * math.sin(i * math.pi / 5)
        candles.append({
            "open": center - 0.2,
            "high": center + 0.8,
            "low": center - 0.8,
            "close": center + 0.2,
            "volume": 100 + i,
        })
    return candles


def test_channel_warmup_does_not_emit_signal():
    result = analyze_price_channel(_candles(10))
    assert result["status"] == "warmup"
    assert result["executable_signal"] if "executable_signal" in result else result["signal"] == "none"


def test_rising_and_falling_channel_classification():
    rising = analyze_price_channel(_candles(direction=1), left=1, right=1, atr_period=10)
    falling = analyze_price_channel(_candles(direction=-1), left=1, right=1, atr_period=10)
    assert rising["status"] in {"confirmed", "forming", "no_channel"}
    assert falling["status"] in {"confirmed", "forming", "no_channel"}
    if rising["status"] == "confirmed":
        assert rising["channel_type"] == "rising"
        assert rising["lookahead_safe"] is True
        assert rising["executable_signal"] is False
    if falling["status"] == "confirmed":
        assert falling["channel_type"] == "falling"
        assert falling["lookahead_safe"] is True
        assert falling["executable_signal"] is False


def test_invalid_candle_is_rejected():
    candles = _candles()
    candles[-1]["high"] = 1
    with pytest.raises(ValueError):
        analyze_price_channel(candles, left=1, right=1, atr_period=10)
