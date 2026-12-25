from backend.backtest.pattern_oos_cli import DETECTORS
from backend.backtest.pattern_oos_validation import SUPPORTED_PATTERNS


def _flat_klines(count=60):
    return [
        {"open_time": i * 60_000, "close_time": (i + 1) * 60_000 - 1,
         "open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0,
         "volume": 10.0}
        for i in range(count)
    ]


def test_channel_and_sweep_candidates_are_registered_for_oos():
    names = {
        "channel_upside_breakout", "channel_downside_breakout",
        "bullish_liquidity_sweep", "bearish_liquidity_sweep",
    }
    assert names.issubset(SUPPORTED_PATTERNS)
    assert names.issubset(DETECTORS)


def test_channel_and_sweep_adapters_return_causal_non_candidate_rows():
    candles = _flat_klines()
    for name in (
        "channel_upside_breakout", "channel_downside_breakout",
        "bullish_liquidity_sweep", "bearish_liquidity_sweep",
    ):
        result = DETECTORS[name](candles)
        assert result["pattern"] == name
        assert result["status"] != "confirmed"
        assert result["lookahead_safe"] is True
