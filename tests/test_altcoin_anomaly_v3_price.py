import unittest

from backend.strategy.altcoin_anomaly_v3_price import (
    INTERVAL_MS,
    derive_v3_price_metrics,
)

NOW = 1_800_000_000_000
LATEST = (NOW // INTERVAL_MS) * INTERVAL_MS - INTERVAL_MS


def candles(count, start_close=100.0, step=0.1, breakout=False):
    rows = []
    first = LATEST - (count - 1) * INTERVAL_MS
    for i in range(count):
        close = start_close + i * step
        high = close + 0.2
        low = close - 0.2
        if breakout and i == count - 1:
            close = 110.0
            high = 110.2
        rows.append({
            "open_time": first + i * INTERVAL_MS,
            "close_time": first + i * INTERVAL_MS + INTERVAL_MS - 1,
            "close": close, "high": high, "low": low,
        })
    return rows


def aligned_benchmarks(target):
    groups = [candles(5, start_close=100.0, step=step) for step in (0.05, 0.08)]
    start = target[-5]["open_time"]
    for group in groups:
        for index, row in enumerate(group):
            row["open_time"] = start + index * INTERVAL_MS
            row["close_time"] = row["open_time"] + INTERVAL_MS - 1
    return groups


class V3PriceMetricsTests(unittest.TestCase):
    def test_returns_price_relative_strength_and_closed_breakout(self):
        target = candles(21, breakout=True)
        btc, eth = aligned_benchmarks(target)
        result = derive_v3_price_metrics(target, btc, eth, now_ms=NOW)
        self.assertEqual(result["status"], "success")
        self.assertTrue(result["metrics"]["breakout_confirmed"])
        self.assertEqual(result["metrics"]["target_direction"], "up")
        self.assertGreater(result["metrics"]["relative_strength_vs_btc_percent"], 0)

    def test_missing_history_fails_closed(self):
        result = derive_v3_price_metrics(candles(20), candles(5), candles(5), now_ms=NOW)
        self.assertEqual(result["status"], "incomplete")
        self.assertIsNone(result["metrics"])

    def test_open_candle_is_rejected(self):
        target = candles(21)
        target[-1]["close_time"] = NOW
        btc, eth = aligned_benchmarks(target)
        result = derive_v3_price_metrics(target, btc, eth, now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")

    def test_missing_bar_is_incomplete_history(self):
        target = candles(22)
        target.pop(8)  # Keep 21 observations but create a real 15m gap.
        btc, eth = aligned_benchmarks(target)
        result = derive_v3_price_metrics(target, btc, eth, now_ms=NOW)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["reason"], "target_15m_history_gap")

    def test_non_boundary_timestamp_is_invalid_data(self):
        target = candles(21)
        target[8]["open_time"] += 1
        btc, eth = aligned_benchmarks(target)
        result = derive_v3_price_metrics(target, btc, eth, now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")

    def test_intrabar_wick_without_close_break_is_not_confirmation(self):
        target = candles(21)
        prior_high = max(row["high"] for row in target[:-1])
        target[-1]["high"] = prior_high + 10
        target[-1]["close"] = target[-2]["close"]
        btc, eth = aligned_benchmarks(target)
        result = derive_v3_price_metrics(target, btc, eth, now_ms=NOW)
        self.assertEqual(result["status"], "success")
        self.assertFalse(result["metrics"]["breakout_confirmed"])

    def test_benchmark_history_gap_fails_closed(self):
        target = candles(21)
        btc, eth = aligned_benchmarks(target)
        btc[0]["open_time"] -= INTERVAL_MS
        btc[0]["close_time"] -= INTERVAL_MS
        result = derive_v3_price_metrics(target, btc, eth, now_ms=NOW)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["reason"], "btc_15m_history_gap")


if __name__ == "__main__":
    unittest.main()
