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
    "markPrice": "100.01",
    "indexPrice": "100.00",
    "funding_info": {
        "symbol": "ABCUSDT",
        "adjustedFundingRateCap": "0.02",
        "adjustedFundingRateFloor": "-0.02",
        "fundingIntervalHours": 8,
        "updateTime": NOW - 1000,
    },
}


class V3FundingMetricsTests(unittest.TestCase):
    def test_derives_fresh_funding_rate(self):
        result = derive_v3_funding_metrics(
            SNAPSHOT, now_ms=NOW, expected_symbol="ABCUSDT"
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["metrics"]["funding_rate"], 0.0001)
        self.assertEqual(result["funding_rate_unit"], "decimal_fraction")
        self.assertEqual(result["metrics"]["funding_interval_hours"], 8)
        self.assertAlmostEqual(result["metrics"]["mark_index_basis_percent"], 0.01)
        self.assertTrue(result["metrics"]["funding_rate_within_exchange_bounds"])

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

    def test_missing_funding_info_fails_closed(self):
        snapshot = dict(SNAPSHOT)
        snapshot.pop("funding_info")
        result = derive_v3_funding_metrics(snapshot, now_ms=NOW)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["reason"], "funding_info_metadata_missing_or_mismatched")

    def test_funding_rate_outside_exchange_bounds_is_reported_not_rejected(self):
        snapshot = dict(SNAPSHOT, lastFundingRate="0.03")
        result = derive_v3_funding_metrics(snapshot, now_ms=NOW)
        self.assertEqual(result["status"], "success")
        self.assertFalse(result["metrics"]["funding_rate_within_exchange_bounds"])


    def test_official_funding_info_without_update_time_is_accepted(self):
        snapshot = dict(SNAPSHOT)
        snapshot["funding_info"] = {
            "symbol": "ABCUSDT",
            "adjustedFundingRateCap": "0.004875",
            "adjustedFundingRateFloor": "-0.004875",
            "fundingIntervalHours": 8,
            "disclaimer": True,
            "updateTime": None,
        }
        result = derive_v3_funding_metrics(snapshot, now_ms=NOW)
        self.assertEqual(result["status"], "success")
        self.assertIsNone(result["metrics"]["funding_info_update_time_ms"])
        self.assertEqual(result["metrics"]["funding_interval_hours"], 8)

    def test_supplied_invalid_update_time_is_rejected(self):
        snapshot = dict(SNAPSHOT)
        snapshot["funding_info"] = dict(SNAPSHOT["funding_info"], updateTime="not-a-time")
        result = derive_v3_funding_metrics(snapshot, now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")
        self.assertEqual(result["reason"], "funding_info_metadata_invalid")

    def test_supplied_future_update_time_is_rejected(self):
        snapshot = dict(SNAPSHOT)
        snapshot["funding_info"] = dict(
            SNAPSHOT["funding_info"],
            updateTime=NOW + 5 * 60 * 1000 + 1,
        )
        result = derive_v3_funding_metrics(snapshot, now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")
        self.assertEqual(result["reason"], "funding_info_metadata_invalid")

    def test_next_funding_time_must_follow_snapshot(self):
        snapshot = dict(SNAPSHOT, nextFundingTime=NOW)
        result = derive_v3_funding_metrics(snapshot, now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")


if __name__ == "__main__":
    unittest.main()
