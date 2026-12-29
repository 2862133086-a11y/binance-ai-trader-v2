import unittest

from backend.strategy.altcoin_anomaly_v3_btc import (
    DIRECTION_THRESHOLD_PERCENT,
    HOUR_MS,
    derive_v3_btc_environment_metrics,
)

NOW = 1_800_000_000_000
LATEST = (NOW // HOUR_MS) * HOUR_MS - HOUR_MS


def candles(*, change=0.6):
    first = LATEST - 3 * HOUR_MS
    rows = []
    for index in range(4):
        opened = first + index * HOUR_MS
        rows.append({
            "open_time": opened,
            "close_time": opened + HOUR_MS - 1,
            "close": 100.0 + change * index / 3,
        })
    return rows


class V3BTCEnvironmentTests(unittest.TestCase):
    def test_derives_bullish_btc_trend(self):
        result = derive_v3_btc_environment_metrics(candles(), now_ms=NOW)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["metrics"]["btc_trend"], "up")
        self.assertTrue(result["closed_candles_only"])

    def test_derives_bearish_btc_trend(self):
        result = derive_v3_btc_environment_metrics(
            candles(change=-0.6), now_ms=NOW
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["metrics"]["btc_trend"], "down")

    def test_small_move_is_neutral(self):
        result = derive_v3_btc_environment_metrics(
            candles(change=0.01), now_ms=NOW
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["metrics"]["btc_trend"], "neutral")

    def test_direction_threshold_is_explicit(self):
        self.assertEqual(DIRECTION_THRESHOLD_PERCENT, 0.05)

    def test_insufficient_history_fails_closed(self):
        result = derive_v3_btc_environment_metrics(candles()[:-1], now_ms=NOW)
        self.assertEqual(result["status"], "incomplete")
        self.assertIsNone(result["metrics"])

    def test_gap_fails_closed(self):
        history = candles()
        first = history[0]
        history.insert(0, {
            "open_time": first["open_time"] - HOUR_MS,
            "close_time": first["open_time"] - 1,
            "close": first["close"],
        })
        history.pop(2)
        result = derive_v3_btc_environment_metrics(history, now_ms=NOW)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["reason"], "btc_environment_1h_history_gap")

    def test_stale_history_fails_closed(self):
        history = candles()
        for row in history:
            row["open_time"] -= HOUR_MS
            row["close_time"] -= HOUR_MS
        result = derive_v3_btc_environment_metrics(history, now_ms=NOW)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["reason"], "btc_environment_latest_1h_candle_stale")

    def test_open_candle_is_rejected(self):
        history = candles()
        history[-1]["close_time"] = NOW
        result = derive_v3_btc_environment_metrics(history, now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")


if __name__ == "__main__":
    unittest.main()
