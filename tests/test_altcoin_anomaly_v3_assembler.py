import unittest

from backend.strategy.altcoin_anomaly_score_v3 import AUX_REQUIRED, CORE_REQUIRED
from backend.strategy.altcoin_anomaly_v3_assembler import (
    REQUIRED_ADAPTERS,
    assemble_v3_metrics,
)


def adapter_results():
    values = {
        "volume_slot": {"same_utc_slot_quote_volume_ratio": 2.0},
        "taker_flow": {
            "quote_volume_vs_median_ratio": 2.0,
            "taker_buy_ratio": 0.6,
            "taker_net_flow_quote_usdt": 100.0,
            "baseline_quote_volume_median_usdt": 1000.0,
            "taker_buy_ratio_last_4": [0.6, 0.6, 0.55, 0.58],
        },
        "open_interest": {
            "oi_change_1h_percent": 1.0,
            "price_change_1h_percent": 0.8,
            "oi_change_last_4_percent": [0.1, 0.2, 0.3, 0.4],
        },
        "price": {
            "price_change_1h_percent": 0.8,
            "price_change_4x15m_percent": 0.8,
            "relative_strength_vs_btc_percent": 0.4,
            "relative_strength_vs_eth_percent": 0.3,
            "breakout_confirmed": True,
            "breakout_percent": 0.2,
            "target_direction": "up",
        },
        "order_book": {
            "order_book_imbalance": 0.2,
            "spread_bps": 1.5,
            "max_side_impact_bps": 4.0,
        },
        "ma_trend": {
            "ma_aligned": True,
            "ma_slopes_aligned": True,
            "price_on_trend_side": True,
        },
        "volatility": {"volatility_ratio": 2.0},
        "multi_timeframe": {
            "trend_5m": "up",
            "trend_15m": "up",
            "trend_1h": "up",
        },
        "funding": {"funding_rate": 0.0001},
        "btc_environment": {"btc_trend": "up"},
    }
    return {
        name: {"status": "success", "metrics": values[name]}
        for name in REQUIRED_ADAPTERS
    }


class V3MetricsAssemblerTests(unittest.TestCase):
    def test_assembles_all_required_metrics(self):
        result = assemble_v3_metrics(adapter_results())
        self.assertEqual(result["status"], "success")
        self.assertEqual(set(CORE_REQUIRED + AUX_REQUIRED) - set(result["metrics"]), set())
        self.assertFalse(result["data_quality_gate_evaluated"])
        self.assertFalse(result["trading_enabled"])
        self.assertEqual(result["metric_sources"]["price_change_1h_percent"], "open_interest")

    def test_missing_adapter_fails_closed(self):
        inputs = adapter_results()
        inputs.pop("funding")
        result = assemble_v3_metrics(inputs)
        self.assertEqual(result["status"], "incomplete")
        self.assertIn("funding", result["missing_adapters"])
        self.assertIsNone(result["metrics"])

    def test_incomplete_adapter_fails_closed(self):
        inputs = adapter_results()
        inputs["volatility"] = {"status": "incomplete", "metrics": None}
        result = assemble_v3_metrics(inputs)
        self.assertEqual(result["status"], "incomplete")
        self.assertIn("volatility", result["failed_adapters"])

    def test_invalid_adapter_takes_precedence(self):
        inputs = adapter_results()
        inputs["order_book"] = {"status": "invalid_data", "metrics": None}
        result = assemble_v3_metrics(inputs)
        self.assertEqual(result["status"], "invalid_data")

    def test_conflicting_duplicate_metric_is_rejected(self):
        inputs = adapter_results()
        inputs["price"]["metrics"]["price_change_1h_percent"] = 1.2
        result = assemble_v3_metrics(inputs)
        self.assertEqual(result["status"], "invalid_data")
        self.assertIn("price_change_1h_percent", result["conflicting_metrics"])

    def test_missing_required_metric_fails_closed(self):
        inputs = adapter_results()
        inputs["funding"]["metrics"].pop("funding_rate")
        result = assemble_v3_metrics(inputs)
        self.assertEqual(result["status"], "incomplete")
        self.assertIn("funding_rate", result["missing_metrics"])

    def test_none_required_metric_fails_closed(self):
        inputs = adapter_results()
        inputs["btc_environment"]["metrics"]["btc_trend"] = None
        result = assemble_v3_metrics(inputs)
        self.assertEqual(result["status"], "incomplete")
        self.assertIn("btc_trend", result["missing_metrics"])

    def test_non_dict_input_is_rejected(self):
        with self.assertRaises(ValueError):
            assemble_v3_metrics([])


if __name__ == "__main__":
    unittest.main()
