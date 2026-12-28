import unittest

from backend.strategy.altcoin_anomaly_v3_data import (
    INTERVAL_MS,
    derive_same_utc_slot_quote_volume_ratio,
    derive_taker_flow_metrics,
)


NOW_MS = 1_800_000_000_000
LATEST_OPEN = (NOW_MS // INTERVAL_MS) * INTERVAL_MS - INTERVAL_MS


def candle(open_time, quote=1000.0, taker=600.0):
    return {
        "open_time": open_time,
        "close_time": open_time + INTERVAL_MS - 1,
        "quote_volume": quote,
        "taker_buy_quote_volume": taker,
    }


class V3FifteenMinuteDataTests(unittest.TestCase):
    def test_same_utc_slot_ratio_uses_exact_previous_three_days(self):
        values = [
            candle(LATEST_OPEN, quote=600.0),
            candle(LATEST_OPEN - 86_400_000, quote=100.0),
            candle(LATEST_OPEN - 2 * 86_400_000, quote=200.0),
            candle(LATEST_OPEN - 3 * 86_400_000, quote=300.0),
        ]
        result = derive_same_utc_slot_quote_volume_ratio(
            list(reversed(values)), now_ms=NOW_MS
        )
        self.assertEqual(result["status"], "success")
        self.assertAlmostEqual(result["ratio"], 3.0)
        self.assertAlmostEqual(result["metrics"]["same_utc_slot_quote_volume_ratio"], 3.0)
        self.assertEqual(result["prior_three_slot_average_quote_volume_usdt"], 200.0)

    def test_same_utc_slot_missing_history_fails_closed(self):
        values = [
            candle(LATEST_OPEN, quote=600.0),
            candle(LATEST_OPEN - 86_400_000, quote=100.0),
        ]
        result = derive_same_utc_slot_quote_volume_ratio(values, now_ms=NOW_MS)
        self.assertEqual(result["status"], "incomplete")
        self.assertIsNone(result["ratio"])

    def test_same_utc_slot_zero_baseline_fails_closed(self):
        values = [
            candle(LATEST_OPEN, quote=600.0),
            candle(LATEST_OPEN - 86_400_000, quote=0.0),
            candle(LATEST_OPEN - 2 * 86_400_000, quote=0.0),
            candle(LATEST_OPEN - 3 * 86_400_000, quote=0.0),
        ]
        result = derive_same_utc_slot_quote_volume_ratio(values, now_ms=NOW_MS)
        self.assertEqual(result["status"], "incomplete")
        self.assertIsNone(result["ratio"])

    def test_duplicate_same_slot_is_invalid(self):
        values = [
            candle(LATEST_OPEN),
            candle(LATEST_OPEN),
            candle(LATEST_OPEN - 86_400_000),
            candle(LATEST_OPEN - 2 * 86_400_000),
            candle(LATEST_OPEN - 3 * 86_400_000),
        ]
        result = derive_same_utc_slot_quote_volume_ratio(values, now_ms=NOW_MS)
        self.assertEqual(result["status"], "invalid_data")

    def test_taker_flow_uses_21_closed_bars_and_returns_last_four_buy_ratios(self):
        opens = [
            LATEST_OPEN - (20 - index) * INTERVAL_MS
            for index in range(21)
        ]
        ratios = [0.50] * 17 + [0.55, 0.60, 0.65, 0.70]
        values = [
            candle(open_time, quote=1000.0, taker=1000.0 * ratio)
            for open_time, ratio in zip(opens, ratios)
        ]
        result = derive_taker_flow_metrics(values, now_ms=NOW_MS)
        self.assertEqual(result["status"], "success")
        metrics = result["metrics"]
        self.assertEqual(metrics["taker_buy_ratio_last_4"], [0.55, 0.60, 0.65, 0.70])
        self.assertAlmostEqual(metrics["taker_buy_ratio"], 0.70)
        self.assertAlmostEqual(metrics["taker_net_flow_quote_usdt"], 400.0)
        self.assertAlmostEqual(metrics["baseline_quote_volume_median_usdt"], 1000.0)
        self.assertEqual(result["closed_candle_count"], 21)

    def test_taker_flow_gap_fails_closed(self):
        opens = [
            LATEST_OPEN - (20 - index) * INTERVAL_MS
            for index in range(21)
        ]
        opens[10] += 1
        values = [candle(open_time) for open_time in opens]
        result = derive_taker_flow_metrics(values, now_ms=NOW_MS)
        self.assertEqual(result["status"], "incomplete")
        self.assertIsNone(result["metrics"])

    def test_taker_flow_stale_latest_candle_fails_closed(self):
        opens = [
            LATEST_OPEN - (21 - index) * INTERVAL_MS
            for index in range(21)
        ]
        result = derive_taker_flow_metrics(
            [candle(open_time) for open_time in opens], now_ms=NOW_MS
        )
        self.assertEqual(result["status"], "incomplete")
        self.assertIsNone(result["metrics"])

    def test_taker_flow_zero_volume_in_last_four_fails_closed(self):
        opens = [
            LATEST_OPEN - (20 - index) * INTERVAL_MS
            for index in range(21)
        ]
        values = [candle(open_time) for open_time in opens]
        values[-2]["quote_volume"] = 0.0
        values[-2]["taker_buy_quote_volume"] = 0.0
        result = derive_taker_flow_metrics(values, now_ms=NOW_MS)
        self.assertEqual(result["status"], "incomplete")
        self.assertIsNone(result["metrics"])

    def test_taker_flow_missing_taker_quote_volume_fails_closed(self):
        opens = [
            LATEST_OPEN - (20 - index) * INTERVAL_MS
            for index in range(21)
        ]
        values = [candle(open_time) for open_time in opens]
        values[-1]["taker_buy_quote_volume"] = None
        result = derive_taker_flow_metrics(values, now_ms=NOW_MS)
        self.assertEqual(result["status"], "incomplete")
        self.assertIsNone(result["metrics"])


if __name__ == "__main__":
    unittest.main()
