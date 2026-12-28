import unittest

from backend.strategy.altcoin_anomaly_v3_volatility import (
    INTERVAL_MS,
    REQUIRED_CANDLES,
    derive_v3_volatility_metrics,
)

NOW = 1_800_000_000_000
LATEST = (NOW // INTERVAL_MS) * INTERVAL_MS - INTERVAL_MS


def candles(*, baseline_step=0.1, current_step=0.5):
    first = LATEST - (REQUIRED_CANDLES - 1) * INTERVAL_MS
    result = []
    close = 100.0
    for index in range(REQUIRED_CANDLES):
        if index > 0:
            step = baseline_step if index <= 48 else current_step
            close *= 1.0 + step / 100.0
        opened = first + index * INTERVAL_MS
        result.append({
            "open_time": opened,
            "close_time": opened + INTERVAL_MS - 1,
            "close": close,
        })
    return result


class V3VolatilityMetricsTests(unittest.TestCase):
    def test_derives_current_to_prior_12h_volatility_ratio(self):
        result = derive_v3_volatility_metrics(candles(), now_ms=NOW)
        self.assertEqual(result["status"], "success")
        self.assertGreater(result["metrics"]["volatility_ratio"], 1.5)
        self.assertEqual(result["baseline_window_count"], 12)
        self.assertEqual(len(result["prior_12h_hourly_realized_volatility_percent"]), 12)
        self.assertTrue(result["closed_candles_only"])

    def test_insufficient_history_fails_closed(self):
        result = derive_v3_volatility_metrics(candles()[:-1], now_ms=NOW)
        self.assertEqual(result["status"], "incomplete")
        self.assertIsNone(result["metrics"])

    def test_real_15m_gap_fails_closed(self):
        history = candles()
        first = history[0]
        history.insert(0, {
            "open_time": first["open_time"] - INTERVAL_MS,
            "close_time": first["open_time"] - 1,
            "close": first["close"],
        })
        history.pop(11)
        result = derive_v3_volatility_metrics(history, now_ms=NOW)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["reason"], "volatility_15m_history_gap")

    def test_stale_latest_candle_fails_closed(self):
        history = candles()
        for row in history:
            row["open_time"] -= INTERVAL_MS
            row["close_time"] -= INTERVAL_MS
        result = derive_v3_volatility_metrics(history, now_ms=NOW)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["reason"], "volatility_latest_15m_candle_stale")

    def test_open_candle_is_rejected(self):
        history = candles()
        history[-1]["close_time"] = NOW
        result = derive_v3_volatility_metrics(history, now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")

    def test_zero_baseline_fails_closed(self):
        history = candles(baseline_step=0.0)
        result = derive_v3_volatility_metrics(history, now_ms=NOW)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["reason"], "volatility_baseline_zero_or_invalid")

    def test_duplicate_timestamp_is_rejected(self):
        history = candles()
        history[-1]["open_time"] = history[-2]["open_time"]
        result = derive_v3_volatility_metrics(history, now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")

    def test_non_positive_close_is_rejected(self):
        history = candles()
        history[-1]["close"] = 0
        result = derive_v3_volatility_metrics(history, now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")


if __name__ == "__main__":
    unittest.main()
