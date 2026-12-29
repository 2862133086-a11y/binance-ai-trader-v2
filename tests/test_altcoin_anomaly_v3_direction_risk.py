import unittest

from backend.strategy.altcoin_anomaly_v3_direction_risk import (
    assess_v3_direction,
    assess_v3_market_risk,
)


class V3DirectionRiskTests(unittest.TestCase):
    def test_direction_separates_aligned_from_opposed_evidence(self):
        result = assess_v3_direction({
            "target_direction": "up",
            "price_change_1h_percent": 1.2,
            "relative_strength_vs_btc_percent": 0.8,
            "relative_strength_vs_eth_percent": 0.6,
            "taker_net_flow_quote_usdt": 12000,
            "order_book_imbalance": 0.3,
        })
        self.assertEqual(result["alignment"], "aligned")
        self.assertEqual(result["aligned_count"], 4)

    def test_direction_detects_conflicting_signals(self):
        result = assess_v3_direction({
            "target_direction": "down",
            "price_change_1h_percent": -1.2,
            "relative_strength_vs_btc_percent": 0.8,
            "relative_strength_vs_eth_percent": 0.6,
            "taker_net_flow_quote_usdt": 12000,
            "order_book_imbalance": -0.3,
        })
        self.assertEqual(result["alignment"], "mixed")
        self.assertEqual(result["aligned_count"], 2)
        self.assertEqual(result["opposed_count"], 2)

    def test_missing_direction_input_fails_closed(self):
        result = assess_v3_direction({"target_direction": "up"})
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["direction"], "unknown")

    def test_neutral_target_has_no_directional_edge(self):
        result = assess_v3_direction({"target_direction": "neutral"})
        self.assertEqual(result["alignment"], "no_directional_edge")

    def test_funding_interval_and_basis_are_reported(self):
        result = assess_v3_market_risk({
            "funding_rate": -0.01329936,
            "funding_interval_hours": 1,
            "funding_rate_cap": 0.02,
            "funding_rate_floor": -0.02,
            "mark_price": 0.48243906,
            "index_price": 0.53420685,
            "spread_bps": 1.95,
            "max_side_impact_bps": 4.1,
        })
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["funding_interval_hours"], 1.0)
        self.assertIn("funding_rate_near_exchange_bound", result["flags"])
        self.assertLess(result["mark_index_basis_percent"], -9.0)
        self.assertFalse(result["participation_allowed"])

    def test_missing_funding_metadata_blocks_assessment(self):
        result = assess_v3_market_risk({"funding_rate": -0.001})
        self.assertEqual(result["status"], "incomplete")
        self.assertFalse(result["participation_allowed"])

    def test_rate_outside_exchange_bounds_is_flagged(self):
        result = assess_v3_market_risk({
            "funding_rate": -0.021,
            "funding_interval_hours": 1,
            "funding_rate_cap": 0.02,
            "funding_rate_floor": -0.02,
            "mark_price": 100,
            "index_price": 101,
            "spread_bps": 2,
            "max_side_impact_bps": 3,
        })
        self.assertIn("funding_rate_outside_exchange_bounds", result["flags"])


if __name__ == "__main__":
    unittest.main()
