import unittest

from backend.strategy.altcoin_anomaly_v3_oi import (
    INTERVAL_MS,
    derive_v3_open_interest_metrics,
)


NOW_MS = 1_800_000_000_000
LATEST = (NOW_MS // INTERVAL_MS) * INTERVAL_MS - INTERVAL_MS


def records(values, timestamps=None):
    if timestamps is None:
        timestamps = [LATEST - (4 - index) * INTERVAL_MS for index in range(5)]
    return [
        {"timestamp": timestamp, "open_interest": value}
        for timestamp, value in zip(timestamps, values)
    ]


class V3OpenInterestAdapterTests(unittest.TestCase):
    def test_derives_one_hour_and_four_interval_changes(self):
        data = records([100.0, 101.0, 103.02, 104.0, 110.0])
        result = derive_v3_open_interest_metrics(
            data, now_ms=NOW_MS, price_change_1h_percent=4.0
        )
        self.assertEqual(result["status"], "success")
        metrics = result["metrics"]
        self.assertAlmostEqual(metrics["oi_change_1h_percent"], 10.0)
        self.assertAlmostEqual(metrics["price_change_1h_percent"], 4.0)
        self.assertEqual(len(metrics["oi_change_last_4_percent"]), 4)
        self.assertAlmostEqual(metrics["oi_change_last_4_percent"][0], 1.0)
        self.assertAlmostEqual(metrics["oi_change_last_4_percent"][1], 2.0)
        self.assertEqual(result["observation_count"], 5)

    def test_requires_five_observations(self):
        result = derive_v3_open_interest_metrics(
            records([100.0, 101.0, 102.0, 103.0])[:4],
            now_ms=NOW_MS,
            price_change_1h_percent=1.0,
        )
        self.assertEqual(result["status"], "incomplete")
        self.assertIsNone(result["metrics"])

    def test_rejects_duplicate_timestamps(self):
        data = records([100.0, 101.0, 102.0, 103.0, 104.0])
        data[-1]["timestamp"] = data[-2]["timestamp"]
        result = derive_v3_open_interest_metrics(
            data, now_ms=NOW_MS, price_change_1h_percent=1.0
        )
        self.assertEqual(result["status"], "invalid_data")

    def test_gap_in_last_five_observations_fails_closed(self):
        timestamps = [LATEST - (4 - index) * INTERVAL_MS for index in range(5)]
        timestamps[2] += 1
        result = derive_v3_open_interest_metrics(
            records([100, 101, 102, 103, 104], timestamps),
            now_ms=NOW_MS,
            price_change_1h_percent=1.0,
        )
        self.assertEqual(result["status"], "invalid_data")

    def test_stale_latest_observation_fails_closed(self):
        timestamps = [LATEST - (5 - index) * INTERVAL_MS for index in range(5)]
        result = derive_v3_open_interest_metrics(
            records([100, 101, 102, 103, 104], timestamps),
            now_ms=NOW_MS,
            price_change_1h_percent=1.0,
        )
        self.assertEqual(result["status"], "incomplete")

    def test_rejects_zero_negative_boolean_and_non_finite_oi(self):
        for bad in (0, -1, True, float("nan"), float("inf")):
            data = records([100, 101, 102, 103, 104])
            data[-1]["open_interest"] = bad
            result = derive_v3_open_interest_metrics(
                data, now_ms=NOW_MS, price_change_1h_percent=1.0
            )
            self.assertEqual(result["status"], "invalid_data")

    def test_rejects_unaligned_timestamp(self):
        data = records([100, 101, 102, 103, 104])
        data[-1]["timestamp"] += 1
        result = derive_v3_open_interest_metrics(
            data, now_ms=NOW_MS, price_change_1h_percent=1.0
        )
        self.assertEqual(result["status"], "invalid_data")

    def test_rejects_future_dated_records(self):
        data = records([100, 101, 102, 103, 104])
        data[-1]["timestamp"] = (NOW_MS // INTERVAL_MS + 2) * INTERVAL_MS
        result = derive_v3_open_interest_metrics(
            data, now_ms=NOW_MS, price_change_1h_percent=1.0
        )
        self.assertEqual(result["status"], "invalid_data")

    def test_rejects_invalid_price_change(self):
        for bad in (True, float("nan"), "1.0"):
            with self.assertRaises(ValueError):
                derive_v3_open_interest_metrics(
                    records([100, 101, 102, 103, 104]),
                    now_ms=NOW_MS,
                    price_change_1h_percent=bad,
                )


if __name__ == "__main__":
    unittest.main()
