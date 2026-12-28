import unittest

from backend.strategy.altcoin_anomaly_v3_funding import (
    MAX_SNAPSHOT_AGE_MS,
    derive_v3_funding_metrics,
)

NOW = 1_800_000_000_000
SNAPSHOT = {
    "symbol": "ABCUSDT",
    "lastFundingRate": "0.0001",
    "time": NOW,
    "nextFundingTime": NOW + 8 * 60 * 60 * 1000,
}


class V3FundingMetricsTests(unittest.TestCase):
    def test_derives_fresh_funding_rate(self):
        result = derive_v3_funding_metrics(
            SNAPSHOT, now_ms=NOW, expected_symbol="ABCUSDT"
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["metrics"]["funding_rate"], 0.0001)
        self.assertEqual(result["funding_rate_unit"], "decimal_fraction")

    def test_negative_funding_rate_is_preserved(self):
        snapshot = dict(SNAPSHOT, lastFundingRate="-0.0003")
        result = derive_v3_funding_metrics(snapshot, now_ms=NOW)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["metrics"]["funding_rate"], -0.0003)

    def test_stale_snapshot_fails_closed(self):
        snapshot = dict(SNAPSHOT, time=NOW - MAX_SNAPSHOT_AGE_MS - 1)
        result = derive_v3_funding_metrics(snapshot, now_ms=NOW)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["reason"], "funding_snapshot_stale")

    def test_future_snapshot_beyond_tolerance_is_rejected(self):
        snapshot = dict(SNAPSHOT, time=NOW + 5 * 60 * 1000 + 1)
        result = derive_v3_funding_metrics(snapshot, now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")
        self.assertEqual(result["reason"], "funding_snapshot_from_future")

    def test_symbol_mismatch_is_rejected(self):
        result = derive_v3_funding_metrics(
            SNAPSHOT, now_ms=NOW, expected_symbol="XYZUSDT"
        )
        self.assertEqual(result["status"], "invalid_data")
        self.assertEqual(result["reason"], "funding_symbol_mismatch")

    def test_invalid_rate_is_rejected(self):
        snapshot = dict(SNAPSHOT, lastFundingRate="nan")
        result = derive_v3_funding_metrics(snapshot, now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")

    def test_boolean_rate_is_rejected(self):
        snapshot = dict(SNAPSHOT, lastFundingRate=True)
        result = derive_v3_funding_metrics(snapshot, now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")

    def test_next_funding_time_must_follow_snapshot(self):
        snapshot = dict(SNAPSHOT, nextFundingTime=NOW)
        result = derive_v3_funding_metrics(snapshot, now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")


if __name__ == "__main__":
    unittest.main()
