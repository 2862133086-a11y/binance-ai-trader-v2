import unittest

from backend.strategy.altcoin_anomaly_v3_ma import (
    HOUR_MS,
    derive_v3_ma_trend_metrics,
)

NOW = 1_800_000_000_000
LATEST = (NOW // HOUR_MS) * HOUR_MS - HOUR_MS


def candles(count=51, *, start=100.0, step=1.0):
    first = LATEST - (count - 1) * HOUR_MS
    return [
        {
            "open_time": first + index * HOUR_MS,
            "close_time": first + index * HOUR_MS + HOUR_MS - 1,
            "close": start + index * step,
        }
        for index in range(count)
    ]


class V3MATrendTests(unittest.TestCase):
    def test_uptrend_flags_align(self):
        result = derive_v3_ma_trend_metrics(
            candles(), now_ms=NOW, target_direction="up"
        )
        self.assertEqual(result["status"], "success")
        metrics = result["metrics"]
        self.assertTrue(metrics["ma_aligned"])
        self.assertTrue(metrics["ma_slopes_aligned"])
        self.assertTrue(metrics["price_on_trend_side"])

    def test_downtrend_flags_align(self):
        result = derive_v3_ma_trend_metrics(
            candles(start=200.0, step=-1.0),
            now_ms=NOW,
            target_direction="down",
        )
        self.assertEqual(result["status"], "success")
        metrics = result["metrics"]
        self.assertTrue(metrics["ma_aligned"])
        self.assertTrue(metrics["ma_slopes_aligned"])
        self.assertTrue(metrics["price_on_trend_side"])

    def test_neutral_direction_does_not_claim_alignment(self):
        result = derive_v3_ma_trend_metrics(
            candles(), now_ms=NOW, target_direction="neutral"
        )
        self.assertEqual(result["status"], "success")
        self.assertFalse(result["metrics"]["ma_aligned"])
        self.assertFalse(result["metrics"]["ma_slopes_aligned"])
        self.assertFalse(result["metrics"]["price_on_trend_side"])

    def test_insufficient_history_fails_closed(self):
        result = derive_v3_ma_trend_metrics(
            candles(50), now_ms=NOW, target_direction="up"
        )
        self.assertEqual(result["status"], "incomplete")
        self.assertIsNone(result["metrics"])

    def test_missing_hour_fails_closed(self):
        history = candles(52)
        history.pop(10)
        result = derive_v3_ma_trend_metrics(
            history, now_ms=NOW, target_direction="up"
        )
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["reason"], "ma_1h_history_gap")

    def test_stale_latest_candle_fails_closed(self):
        history = candles()
        for row in history:
            row["open_time"] -= HOUR_MS
            row["close_time"] -= HOUR_MS
        result = derive_v3_ma_trend_metrics(
            history, now_ms=NOW, target_direction="up"
        )
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["reason"], "ma_latest_1h_candle_stale")

    def test_non_boundary_timestamp_is_invalid(self):
        history = candles()
        history[10]["open_time"] += 1
        result = derive_v3_ma_trend_metrics(
            history, now_ms=NOW, target_direction="up"
        )
        self.assertEqual(result["status"], "invalid_data")

    def test_invalid_direction_is_rejected(self):
        with self.assertRaises(ValueError):
            derive_v3_ma_trend_metrics(
                candles(), now_ms=NOW, target_direction="sideways"
            )


if __name__ == "__main__":
    unittest.main()
