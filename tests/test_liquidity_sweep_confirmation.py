"""Tests for post-event liquidity confirmation labels."""
import pytest

from backend.strategy.liquidity_sweep_confirmation import classify_liquidity_event


def candle(close, high=None, low=None):
    return {
        "open": close, "high": close if high is None else high,
        "low": close if low is None else low, "close": close,
        "volume": 100,
    }


def test_high_side_sweep_reclaim_requires_followup_close():
    result = classify_liquidity_event(
        side="high", level_low=100, level_high=101,
        followup_klines=[candle(99.8)], required_closes=1,
    )
    assert result["classification"] == "upside_liquidity_sweep_reclaimed"
    assert result["status"] == "confirmed"
    assert result["executable_signal"] is False


def test_high_side_sustained_breakout_requires_consecutive_closes():
    result = classify_liquidity_event(
        side="high", level_low=100, level_high=101,
        followup_klines=[candle(101.2), candle(101.4)],
        breakout_buffer=0.1, required_closes=2,
    )
    assert result["classification"] == "upside_breakout_maintained"


def test_low_side_sweep_and_breakout_are_symmetric():
    sweep = classify_liquidity_event(
        side="low", level_low=99, level_high=100,
        followup_klines=[candle(100.2)], required_closes=1,
    )
    breakout = classify_liquidity_event(
        side="low", level_low=99, level_high=100,
        followup_klines=[candle(98.8), candle(98.7)],
        breakout_buffer=0.1, required_closes=2,
    )
    assert sweep["classification"] == "downside_liquidity_sweep_reclaimed"
    assert breakout["classification"] == "downside_breakout_maintained"


def test_missing_or_choppy_followup_stays_uncertain():
    missing = classify_liquidity_event(
        side="high", level_low=100, level_high=101,
        followup_klines=[], required_closes=2,
    )
    choppy = classify_liquidity_event(
        side="high", level_low=100, level_high=101,
        followup_klines=[candle(101.2), candle(100.5)],
        required_closes=2,
    )
    assert missing["status"] == "uncertain"
    assert choppy["classification"] == "unconfirmed_or_choppy"


@pytest.mark.parametrize("kwargs", [
    {"side": "both", "level_low": 1, "level_high": 2},
    {"side": "high", "level_low": 2, "level_high": 1},
    {"side": "low", "level_low": 1, "level_high": 2, "breakout_buffer": -1},
])
def test_invalid_inputs_fail_closed(kwargs):
    args = {"side": "high", "level_low": 1, "level_high": 2}
    args.update(kwargs)
    with pytest.raises(ValueError):
        classify_liquidity_event(**args, followup_klines=[])
