import unittest

from backend.strategy.altcoin_anomaly_v3_quality import (
    MAX_AGE_MS,
    evaluate_v3_data_quality,
)
from backend.strategy.altcoin_anomaly_v3_assembler import REQUIRED_ADAPTERS

NOW = 1_800_000_000_000
HOUR = 60 * 60 * 1000
M15 = 15 * 60 * 1000


def make_adapters(now=NOW):
    close_15m = (now // M15) * M15 - 1
    close_1h = (now // HOUR) * HOUR - 1
    result = {
        "volume_slot": {
            "status": "success", "metrics": {"same_utc_slot_quote_volume_ratio": 1.5},
            "interval": "15m", "current_slot_open_time_utc_ms": close_15m - M15 + 1,
        },
        "taker_flow": {
            "status": "success", "metrics": {"taker_buy_ratio": 0.6},
            "interval": "15m", "closed_candle_count": 21, "timestamp_ms": close_15m,
        },
        "open_interest": {
            "status": "success", "metrics": {"oi_change_1h_percent": 1.0},
            "source": "binance_futures_open_interest_hist", "period": "15m",
            "latest_timestamp_ms": close_15m,
        },
        "price": {
            "status": "success", "metrics": {"price_change_4x15m_percent": 0.5},
            "interval": "15m", "closed_candles_only": True,
            "latest_close_time_ms": close_15m,
        },
        "order_book": {
            "status": "success", "metrics": {"spread_bps": 1.0},
            "closed_snapshot_only": True, "market_impact_notional_usdt": 1000.0,
            "snapshot_timestamp_ms": now - 1000, "received_at_ms": now,
        },
        "ma_trend": {
            "status": "success", "metrics": {"ma_aligned": True},
            "interval": "1h", "observation_count": 51,
            "closed_candles_only": True, "latest_close_time_ms": close_1h,
        },
        "volatility": {
            "status": "success", "metrics": {"volatility_ratio": 1.5},
            "interval": "15m", "observation_count": 53,
            "closed_candles_only": True, "latest_close_time_ms": close_15m,
        },
        "multi_timeframe": {
            "status": "success", "metrics": {"trend_5m": "up"},
            "closed_candles_only": True,
            "latest_close_times_ms": {
                "5m": now - 5 * 60 * 1000,
                "15m": close_15m,
                "1h": close_1h,
            },
        },
        "funding": {
            "status": "success", "metrics": {"funding_rate": 0.0001},
            "source": "binance_usdm_premium_index", "funding_rate_unit": "decimal_fraction",
            "symbol": "ABCUSDT", "snapshot_time_ms": now - 1000,
        },
        "btc_environment": {
            "status": "success", "metrics": {"btc_trend": "up"},
            "interval": "1h", "observation_count": 4,
            "closed_candles_only": True, "latest_close_time_ms": close_1h,
        },
    }
    return result


class V3QualityGateTests(unittest.TestCase):
    def test_all_fresh_valid_adapters_pass(self):
        result = evaluate_v3_data_quality(
            make_adapters(), now_ms=NOW, expected_symbol="ABCUSDT",\n            source_attestations={name: True for name in REQUIRED_ADAPTERS}
        )
        self.assertEqual(result["status"], "passed")
        self.assertTrue(result["data_quality_passed"])
        self.assertEqual(set(result["checked_adapters"]), set(REQUIRED_ADAPTERS))
        self.assertFalse(result["trading_enabled"])

    def test_missing_adapter_fails_closed(self):
        inputs = make_adapters()
        inputs.pop("funding")
        result = evaluate_v3_data_quality(inputs, now_ms=NOW)
        self.assertFalse(result["data_quality_passed"])
        self.assertIn("adapter_missing", {item["code"] for item in result["failures"]})

    def test_incomplete_adapter_fails_closed(self):
        inputs = make_adapters()
        inputs["taker_flow"] = {"status": "incomplete", "metrics": None}
        result = evaluate_v3_data_quality(inputs, now_ms=NOW)
        self.assertFalse(result["data_quality_passed"])
        self.assertIn("adapter_not_successful", {item["code"] for item in result["failures"]})

    def test_stale_order_book_fails_closed(self):
        inputs = make_adapters()
        inputs["order_book"]["snapshot_timestamp_ms"] = NOW - MAX_AGE_MS["order_book"] - 1
        result = evaluate_v3_data_quality(inputs, now_ms=NOW)
        self.assertIn("data_stale", {item["code"] for item in result["failures"]})

    def test_future_funding_snapshot_fails_closed(self):
        inputs = make_adapters()
        inputs["funding"]["snapshot_time_ms"] = NOW + 60 * 1000 + 1
        result = evaluate_v3_data_quality(inputs, now_ms=NOW)
        self.assertIn("timestamp_in_future", {item["code"] for item in result["failures"]})

    def test_wrong_funding_symbol_fails_closed(self):
        inputs = make_adapters()
        inputs["funding"]["symbol"] = "OTHERUSDT"
        result = evaluate_v3_data_quality(\n            inputs, now_ms=NOW, expected_symbol="ABCUSDT",\n            source_attestations={name: True for name in REQUIRED_ADAPTERS},\n        )
        self.assertIn("symbol_mismatch", {item["code"] for item in result["failures"]})

    def test_orderbook_notional_must_remain_1000(self):
        inputs = make_adapters()
        inputs["order_book"]["market_impact_notional_usdt"] = 500
        result = evaluate_v3_data_quality(inputs, now_ms=NOW)
        self.assertIn("market_impact_notional_mismatch", {item["code"] for item in result["failures"]})

    def test_open_candle_attestation_required(self):
        inputs = make_adapters()
        inputs["price"]["closed_candles_only"] = False
        result = evaluate_v3_data_quality(inputs, now_ms=NOW)
        self.assertIn("closed_candle_attestation_missing", {item["code"] for item in result["failures"]})

    def test_missing_source_attestation_fails_closed(self):\n        result = evaluate_v3_data_quality(make_adapters(), now_ms=NOW)\n        self.assertFalse(result["data_quality_passed"])\n        self.assertIn("source_unverified", {item["code"] for item in result["failures"]})\n\n    def test_non_dict_input_fails_closed(self):
        result = evaluate_v3_data_quality(None, now_ms=NOW)
        self.assertEqual(result["status"], "invalid_data")
        self.assertFalse(result["data_quality_passed"])

    def test_invalid_now_rejected(self):
        with self.assertRaises(ValueError):
            evaluate_v3_data_quality(\n                make_adapters(), now_ms=True,\n                source_attestations={name: True for name in REQUIRED_ADAPTERS},\n            )


if __name__ == "__main__":
    unittest.main()
