import unittest

from backend.strategy.altcoin_anomaly_v3_mtf import (
    DIRECTION_THRESHOLD_PERCENT,
    TIMEFRAMES,
    derive_v3_multi_timeframe_metrics,
)

NOW = 1_800_000_000_000


def make_candles(name, *, change=0.4):
    config = TIMEFRAMES[name]
    interval = config["interval_ms"]
    count = config["candle_count"]
    latest = (NOW // interval) * interval - interval
    first = latest - (count - 1) * interval
    rows = []
    for index in range(count):
        price = 100.0 + change * index / (count - 1)
        opened = first + index * interval
        rows.append({
            "open_time": opened,
            "close_time": opened + interval - 1,
            "close": price,
        })
    return rows


def all_timeframes(*, changes=None):
    changes = changes or {}
    return {
        name: make_candles(name, change=changes.get(name, 0.4))
        for name in TIMEFRAMES
    }


class V3MultiTimeframeTests(unittest.TestCase):
    def test_derives_upward_confluence(self):
        result = derive_v3_multi_timeframe_metrics(all_timeframes(), now_ms=NOW)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["metrics"], {
            "trend_5m": "up", "trend_15m": "up", "trend_1h": "up"
        })
        self.assertTrue(result["closed_candles_only"])

    def test_derives_mixed_and_neutral_directions(self):
        result = derive_v3_multi_timeframe_metrics(
            all_timeframes(changes={"5m": -0.4, "15m": 0.01, "1h": 0.4}),
            now_ms=NOW,
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["metrics"]["trend_5m"], "down")
        self.assertEqual(result["metrics"]["trend_15m"], "neutral")
        self.assertEqual(result["metrics"]["trend_1h"], "up")

    def test_threshold_is_explicit(self):
        self.assertEqual(DIRECTION_THRESHOLD_PERCENT, 0.05)

    def test_missing_timeframe_fails_closed(self):
        data = all_timeframes()
        data.pop("5m")
        result = derive_v3_multi_timeframe_metrics(data, now_ms=NOW)
        self.assertEqual(result["status"], "incomplete")
        self.assertIsNone(result["metrics"])
        self.assertEqual(result["timeframe"], "5m")

    def test_gap_fails_closed(self):
        data = all_timeframes()
        first = data["15m"][0]
        interval = TIMEFRAMES["15m"]["interval_ms"]
        data["15m"].insert(0, {
            "open_time": first["open_time"] - interval,
            "close_time": first["open_time"] - 1,
            "close": first["close"],
        })
        data["15m"].pop(2)
        result = derive_v3_multi_timeframe_metrics(data, now_ms=NOW)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["reason"], "15m_history_gap")

    def test_stale_timeframe_fails_closed(self):
        data = all_timeframes()
        interval = TIMEFRAMES["1h"]["interval_ms"]
        for row in data["1h"]:
            row["open_time"] -= interval
            row["close_time"] -= interval
        result = derive_v3_multi_timeframe_metrics(data, now_ms=NOW)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["reason"], "1h_latest_candle_stale")

    def test_open_candle_is_rejected(self):
        data = all_timeframes()
        data["5m"][-1]["close_time"] = NOW
        result = derive_v3_multi_timeframe_metrics(data, now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")

    def test_non_positive_close_is_rejected(self):
        data = all_timeframes()
        data["15m"][-1]["close"] = 0
        result = derive_v3_multi_timeframe_metrics(data, now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")


if __name__ == "__main__":
    unittest.main()
