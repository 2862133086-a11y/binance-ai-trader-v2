import unittest

from backend.strategy.altcoin_anomaly_v3_orderbook import (
    DEPTH_BAND_BPS,
    MARKET_IMPACT_NOTIONAL_USDT,
    derive_v3_order_book_metrics,
)

NOW = 1_800_000_000_000


def snapshot(*, bids=None, asks=None, timestamp=NOW, received=NOW, update_id=123):
    return {
        "bids": bids if bids is not None else [[99.99, 20.0], [99.95, 20.0]],
        "asks": asks if asks is not None else [[100.01, 20.0], [100.05, 20.0]],
        "timestamp_ms": timestamp,
        "received_at_ms": received,
        "last_update_id": update_id,
    }


class V3OrderBookMetricsTests(unittest.TestCase):
    def test_derives_depth_spread_and_two_sided_impact(self):
        result = derive_v3_order_book_metrics(snapshot(), now_ms=NOW)
        self.assertEqual(result["status"], "success")
        metrics = result["metrics"]
        self.assertAlmostEqual(metrics["order_book_imbalance"], 0.0, places=8)
        self.assertGreater(metrics["spread_bps"], 0.0)
        self.assertGreaterEqual(metrics["buy_impact_bps"], 0.0)
        self.assertGreaterEqual(metrics["sell_impact_bps"], 0.0)
        self.assertEqual(
            result["market_impact_notional_usdt"], MARKET_IMPACT_NOTIONAL_USDT
        )
        self.assertEqual(MARKET_IMPACT_NOTIONAL_USDT, 1000.0)

    def test_bid_ask_imbalance_preserves_direction(self):
        bids = [[99.99, 40.0], [99.95, 40.0]]
        asks = [[100.01, 10.0], [100.05, 10.0]]
        result = derive_v3_order_book_metrics(
            snapshot(bids=bids, asks=asks), now_ms=NOW
        )
        self.assertEqual(result["status"], "success")
        self.assertGreater(result["metrics"]["order_book_imbalance"], 0.0)

    def test_unsorted_bids_are_rejected(self):
        result = derive_v3_order_book_metrics(
            snapshot(bids=[[99.90, 20.0], [99.99, 20.0]]), now_ms=NOW
        )
        self.assertEqual(result["status"], "invalid_data")
        self.assertEqual(result["reason"], "bids_not_strictly_descending")

    def test_unsorted_asks_are_rejected(self):
        result = derive_v3_order_book_metrics(
            snapshot(asks=[[100.10, 20.0], [100.01, 20.0]]), now_ms=NOW
        )
        self.assertEqual(result["status"], "invalid_data")
        self.assertEqual(result["reason"], "asks_not_strictly_ascending")

    def test_duplicate_price_is_rejected(self):
        result = derive_v3_order_book_metrics(
            snapshot(bids=[[99.99, 20.0], [99.99, 10.0]]), now_ms=NOW
        )
        self.assertEqual(result["status"], "invalid_data")
        self.assertEqual(result["reason"], "bids_duplicate_price")

    def test_crossed_or_locked_book_is_rejected(self):
        result = derive_v3_order_book_metrics(
            snapshot(bids=[[100.01, 20.0]], asks=[[100.01, 20.0]]),
            now_ms=NOW,
        )
        self.assertEqual(result["status"], "invalid_data")
        self.assertEqual(result["reason"], "crossed_or_locked_order_book")

    def test_zero_quantity_is_rejected(self):
        result = derive_v3_order_book_metrics(
            snapshot(bids=[[99.99, 0.0]]), now_ms=NOW
        )
        self.assertEqual(result["status"], "invalid_data")

    def test_stale_snapshot_fails_closed(self):
        old = NOW - 5001
        result = derive_v3_order_book_metrics(
            snapshot(timestamp=old, received=old), now_ms=NOW
        )
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["reason"], "order_book_snapshot_stale")

    def test_future_snapshot_is_rejected(self):
        future = NOW + 1001
        result = derive_v3_order_book_metrics(
            snapshot(timestamp=future, received=future), now_ms=NOW
        )
        self.assertEqual(result["status"], "invalid_data")
        self.assertEqual(result["reason"], "snapshot_timestamp_in_future")

    def test_missing_sequence_id_is_rejected(self):
        data = snapshot()
        data["last_update_id"] = None
        result = derive_v3_order_book_metrics(data, now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")

    def test_one_side_insufficient_depth_fails_closed(self):
        result = derive_v3_order_book_metrics(
            snapshot(bids=[[99.99, 1.0], [99.95, 1.0]]), now_ms=NOW
        )
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(
            result["reason"],
            "insufficient_depth_for_two_sided_1000_usdt_impact",
        )
        self.assertIsNone(result["metrics"])

    def test_empty_side_fails_closed(self):
        result = derive_v3_order_book_metrics(snapshot(asks=[]), now_ms=NOW)
        self.assertEqual(result["status"], "incomplete")

    def test_ten_bps_depth_band_boundary_is_inclusive(self):
        # With a 100 mid, exactly 99.90 and 100.10 are included in +/-10 bps.
        result = derive_v3_order_book_metrics(
            snapshot(
                bids=[[99.90, 20.0], [99.89, 20.0]],
                asks=[[100.10, 20.0], [100.11, 20.0]],
            ),
            now_ms=NOW,
        )
        self.assertEqual(result["status"], "success")
        self.assertGreater(result["bid_depth_within_10bps_usdt"], 0.0)
        self.assertGreater(result["ask_depth_within_10bps_usdt"], 0.0)
        self.assertEqual(DEPTH_BAND_BPS, 10.0)

    def test_snapshot_must_have_integer_positive_timestamps(self):
        data = snapshot()
        data["timestamp_ms"] = True
        result = derive_v3_order_book_metrics(data, now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")


if __name__ == "__main__":
    unittest.main()
