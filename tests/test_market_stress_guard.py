import pytest

from backend.risk.market_stress_guard import MarketStressGuard


def _klines(count=8):
    rows = []
    for index in range(count):
        close = 100 + index * 0.1
        rows.append({
            "open_time": index * 300_000, "close_time": (index + 1) * 300_000 - 1,
            "open": close, "high": close + 0.2, "low": close - 0.2,
            "close": close, "volume": 1000,
        })
    return rows


def test_market_stress_guard_allows_normal_market():
    result = MarketStressGuard().evaluate(_klines())
    assert result["status"] == "success"
    assert result["allowed"] is True
    assert result["lookahead_safe"] is True


def test_market_stress_guard_blocks_large_wick_and_gap():
    rows = _klines()
    rows[-1]["high"] = 120
    rows[-1]["open"] = 110
    result = MarketStressGuard().evaluate(rows)
    assert result["allowed"] is False
    assert "extreme_candle_range" in result["breaches"]
    assert "extreme_candle_gap" in result["breaches"]


def test_market_stress_guard_uses_stricter_altcoin_limits():
    rows = _klines()
    rows[-1]["high"] = rows[-1]["close"] + 9
    normal = MarketStressGuard().evaluate(rows, is_altcoin=False)
    altcoin = MarketStressGuard().evaluate(rows, is_altcoin=True)
    assert normal["allowed"] is True
    assert altcoin["allowed"] is False


def test_market_stress_guard_fails_closed_on_invalid_or_insufficient_data():
    guard = MarketStressGuard()
    assert guard.evaluate(_klines(3))["allowed"] is False
    bad = _klines()
    bad[-1]["close"] = float("nan")
    assert guard.evaluate(bad)["allowed"] is False


@pytest.mark.parametrize("kwargs", [
    {"lookback": True}, {"lookback": 1},
    {"max_candle_range_pct": float("nan")},
    {"max_altcoin_gap_pct": 0.2},
])
def test_market_stress_guard_rejects_invalid_configuration(kwargs):
    with pytest.raises(ValueError):
        MarketStressGuard(**kwargs)


def test_market_stress_guard_rejects_accumulation_overflow():
    closes = [1.0, 1e308, 1.0, 1e308, 1.0, 1e308]
    rows = []
    for index, close in enumerate(closes):
        rows.append({
            "open_time": index * 300_000,
            "close_time": (index + 1) * 300_000 - 1,
            "open": close,
            "high": close if close > 1e100 else close * 1.01,
            "low": close * 0.9,
            "close": close,
            "volume": 1000,
        })
    result = MarketStressGuard().evaluate(rows)
    assert result["status"] == "error"
    assert result["allowed"] is False


def test_market_stress_guard_rejects_unclosed_or_nonchronological_candles():
    rows = _klines()
    assert MarketStressGuard().evaluate(rows, now_ms=rows[-1]["close_time"])["allowed"] is False
    rows = _klines()
    rows[-1]["open_time"] = rows[-2]["open_time"]
    assert MarketStressGuard().evaluate(rows)["allowed"] is False


def test_market_stress_guard_rejects_invalid_clock():
    assert MarketStressGuard().evaluate(_klines(), now_ms=True)["allowed"] is False
