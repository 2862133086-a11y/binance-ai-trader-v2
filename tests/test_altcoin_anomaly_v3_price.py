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


class V3PriceMetricsTests(unittest.TestCase):
    def test_returns_price_relative_strength_and_closed_breakout(self):
        target = candles(21, breakout=True)
        btc = candles(5, start_close=100.0, step=0.05)
        eth = candles(5, start_close=100.0, step=0.08)
        # Benchmark timestamps must match the final five target bars.
        btc_start = target[-5]["open_time"]
        eth_start = btc_start
        for i, row in enumerate(btc):
            row["open_time"] = btc_start + i * INTERVAL_MS
            row["close_time"] = row["open_time"] + INTERVAL_MS - 1
        for i, row in enumerate(eth):
            row["open_time"] = eth_start + i * INTERVAL_MS
            row["close_time"] = row["open_time"] + INTERVAL_MS - 1
        result = derive_v3_price_metrics(target, btc, eth, now_ms=NOW)
        self.assertEqual(result["status"], "success")
        self.assertTrue(result["metrics"]["breakout_confirmed"])
        self.assertGreater(result["metrics"]["relative_strength_vs_btc_percent"], 0)

    def test_missing_history_fails_closed(self):
        result = derive_v3_price_metrics(candles(20), candles(5), candles(5), now_ms=NOW)
        self.assertEqual(result["status"], "incomplete")
        self.assertIsNone(result["metrics"])

    def test_open_candle_is_rejected(self):
        target = candles(21)
        target[-1]["close_time"] = NOW
        result = derive_v3_price_metrics(target, candles(5), candles(5), now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")

    def test_gap_fails_closed(self):
        target = candles(21)
        target[8]["open_time"] += 1
        result = derive_v3_price_metrics(target, candles(5), candles(5), now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")

    def test_intrabar_wick_without_close_break_is_not_confirmation(self):
        target = candles(21)
        prior_high = max(row["high"] for row in target[:-1])
        target[-1]["high"] = prior_high + 10
        target[-1]["close"] = target[-2]["close"]
        btc = candles(5)
        eth = candles(5)
        for group in (btc, eth):
            for i, row in enumerate(group):
                row["open_time"] = target[-5]["open_time"] + i * INTERVAL_MS
                row["close_time"] = row["open_time"] + INTERVAL_MS - 1
        result = derive_v3_price_metrics(target, btc, eth, now_ms=NOW)
        self.assertEqual(result["status"], "success")
        self.assertFalse(result["metrics"]["breakout_confirmed"])


if __name__ == "__main__":
    unittest.main()
