import unittest

from backend.strategy.altcoin_anomaly_score_v3 import score_altcoin_anomaly_v3 as _score_v3


def score_altcoin_anomaly_v3(metrics, *, data_quality_passed=False,
                             market_cap_rank=11,
                             market_cap_as_of_ms=1_800_000_000_000,
                             now_ms=1_800_000_000_000):
    return _score_v3(
        metrics,
        data_quality_passed=data_quality_passed,
        market_cap_rank=market_cap_rank,
        market_cap_as_of_ms=market_cap_as_of_ms,
        now_ms=now_ms,
    )


def complete_metrics():
    return {
        "same_utc_slot_quote_volume_ratio": 4.0,
        "quote_volume_vs_median_ratio": 4.0,
        "taker_buy_ratio": 0.7,
        "taker_net_flow_quote_usdt": 1000.0,
        "baseline_quote_volume_median_usdt": 1000.0,
        "taker_buy_ratio_last_4": [0.60, 0.65, 0.70, 0.75],
        "oi_change_1h_percent": 5.0,
        "price_change_1h_percent": 4.0,
        "price_change_4x15m_percent": 4.0,
        "oi_change_last_4_percent": [0.1, 0.2, 0.1, 0.3],
        "relative_strength_vs_btc_percent": 3.0,
        "relative_strength_vs_eth_percent": 3.0,
        "breakout_confirmed": True,
        "breakout_percent": 1.0,
        "order_book_imbalance": 1.0,
        "spread_bps": 1.0,
        "max_side_impact_bps": 4.0,
        "ma_aligned": True,
        "ma_slopes_aligned": True,
        "price_on_trend_side": True,
        "volatility_ratio": 2.0,
        "trend_5m": "up",
        "trend_15m": "up",
        "trend_1h": "up",
        "funding_rate": 0.00005,
        "btc_trend": "up",
        "target_direction": "up",
    }


class AltcoinAnomalyScoreV3Tests(unittest.TestCase):
    def test_full_score_caps_at_120(self):
        result = score_altcoin_anomaly_v3(complete_metrics(), data_quality_passed=True)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["core_score"], 100.0)
        self.assertEqual(result["auxiliary_score"], 20.0)
        self.assertEqual(result["total_score"], 120.0)
        self.assertTrue(result["ranking_eligible"])
        self.assertEqual(result["primary_interval"], "15m")
        self.assertEqual(result["market_impact_notional_usdt"], 1000.0)

    def test_core_admission_threshold_is_50_and_boundary_is_inclusive(self):
        metrics = complete_metrics()
        metrics.update({
            "same_utc_slot_quote_volume_ratio": 3.9,
            "quote_volume_vs_median_ratio": 4.0,
            "taker_buy_ratio": 0.7,
            "taker_net_flow_quote_usdt": 1000.0,
            "taker_buy_ratio_last_4": [0.5, 0.5, 0.5, 0.5],
            "oi_change_1h_percent": 0.0,
            "price_change_1h_percent": 0.0,
            "price_change_4x15m_percent": 0.0,
            "oi_change_last_4_percent": [0.0, 0.0, 0.0, 0.0],
            "relative_strength_vs_btc_percent": 0.0,
            "relative_strength_vs_eth_percent": 0.0,
            "breakout_confirmed": False,
            "breakout_percent": 0.0,
            "order_book_imbalance": 0.0,
            "spread_bps": 1.0,
            "max_side_impact_bps": 100.0,
        })
        result = score_altcoin_anomaly_v3(metrics, data_quality_passed=True)
        self.assertEqual(result["core_score"], 50.0)
        self.assertEqual(result["core_admission"], "ranked")
        self.assertTrue(result["ranking_eligible"])

        metrics["same_utc_slot_quote_volume_ratio"] = 3.8
        below = score_altcoin_anomaly_v3(metrics, data_quality_passed=True)
        self.assertEqual(below["core_score"], 49.5)
        self.assertEqual(below["core_admission"], "watchlist")
        self.assertFalse(below["ranking_eligible"])

        metrics["same_utc_slot_quote_volume_ratio"] = 1.5
        boundary = score_altcoin_anomaly_v3(metrics, data_quality_passed=True)
        self.assertEqual(boundary["core_score"], 38.0)
        self.assertEqual(boundary["core_admission"], "watchlist")
        self.assertFalse(boundary["ranking_eligible"])

        metrics["same_utc_slot_quote_volume_ratio"] = 1.4
        below_watchlist = score_altcoin_anomaly_v3(metrics, data_quality_passed=True)
        self.assertEqual(below_watchlist["core_score"], 37.5)
        self.assertEqual(below_watchlist["core_admission"], "excluded")
        self.assertFalse(below_watchlist["ranking_eligible"])

    def test_missing_core_metric_is_not_zero_filled(self):
        metrics = complete_metrics()
        del metrics["taker_buy_ratio"]
        result = score_altcoin_anomaly_v3(metrics, data_quality_passed=True)
        self.assertEqual(result["status"], "incomplete")
        self.assertIsNone(result["core_score"])
        self.assertFalse(result["ranking_eligible"])
        self.assertIn("taker_buy_ratio", result["missing_core_metrics"])

    def test_auxiliary_score_cannot_change_core_admission(self):
        metrics = complete_metrics()
        metrics.update({
            "same_utc_slot_quote_volume_ratio": 1.0,
            "quote_volume_vs_median_ratio": 1.0,
            "taker_buy_ratio": 0.5,
            "taker_net_flow_quote_usdt": 0.0,
            "taker_buy_ratio_last_4": [0.50, 0.50, 0.50, 0.50],
            "oi_change_1h_percent": 0.0,
            "price_change_1h_percent": 0.0,
            "oi_change_last_4_percent": [0.0, 0.0, 0.0, 0.0],
            "relative_strength_vs_btc_percent": 0.0,
            "relative_strength_vs_eth_percent": 0.0,
            "breakout_confirmed": False,
            "breakout_percent": 0.0,
            "order_book_imbalance": 0.0,
            "spread_bps": 50.0,
            "max_side_impact_bps": 100.0,
        })
        result = score_altcoin_anomaly_v3(metrics, data_quality_passed=True)
        self.assertEqual(result["auxiliary_score"], 20.0)
        self.assertLess(result["core_score"], 50.0)
        self.assertEqual(result["core_admission"], "excluded")
        self.assertFalse(result["ranking_eligible"])

    def test_missing_auxiliary_metric_prevents_ranking_and_total(self):
        metrics = complete_metrics()
        del metrics["funding_rate"]
        result = score_altcoin_anomaly_v3(metrics, data_quality_passed=True)
        self.assertEqual(result["status"], "incomplete")
        self.assertIsNone(result["total_score"])
        self.assertFalse(result["ranking_eligible"])
        self.assertIn("funding_rate", result["missing_auxiliary_metrics"])

    def test_flow_persistence_uses_effective_imbalance_thresholds(self):
        metrics = complete_metrics()
        metrics["taker_buy_ratio_last_4"] = [0.54, 0.55, 0.45, 0.46]
        result = score_altcoin_anomaly_v3(metrics)
        self.assertEqual(result["component_scores"]["core"]["taker_persistence"], 1.25)

    def test_depth_imbalance_saturates_at_half_imbalance(self):
        metrics = complete_metrics()
        metrics["order_book_imbalance"] = 0.25
        result = score_altcoin_anomaly_v3(metrics)
        self.assertEqual(result["component_scores"]["core"]["order_book_imbalance"], 2.0)

    def test_price_momentum_uses_four_closed_15m_bars(self):
        metrics = complete_metrics()
        metrics["price_change_1h_percent"] = 0.0
        metrics["price_change_4x15m_percent"] = 2.0
        result = score_altcoin_anomaly_v3(metrics)
        self.assertEqual(result["component_scores"]["core"]["price_momentum"], 4.0)

    def test_quality_gate_is_mandatory(self):
        result = score_altcoin_anomaly_v3(complete_metrics(), data_quality_passed=False)
        self.assertEqual(result["core_score"], 100.0)
        self.assertFalse(result["ranking_eligible"])


    def test_top_10_market_cap_is_excluded_before_scoring(self):
        result = score_altcoin_anomaly_v3(
            complete_metrics(), data_quality_passed=True, market_cap_rank=10
        )
        self.assertEqual(result["status"], "excluded_top_10_market_cap")
        self.assertIsNone(result["core_score"])
        self.assertIsNone(result["total_score"])
        self.assertFalse(result["ranking_eligible"])

    def test_missing_market_cap_rank_fails_closed(self):
        result = _score_v3(complete_metrics(), data_quality_passed=True)
        self.assertEqual(result["status"], "universe_unverified")
        self.assertIsNone(result["core_score"])
        self.assertFalse(result["ranking_eligible"])

    def test_verified_top10_exclusion_allows_unknown_rank_without_fabricating_one(self):
        result = _score_v3(
            complete_metrics(), data_quality_passed=True,
            market_cap_rank=None, market_cap_as_of_ms=1_800_000_000_000,
            now_ms=1_800_000_000_000, market_cap_top10_exclusion_verified=True,
        )
        self.assertEqual(result["status"], "success")
        self.assertIsNone(result["market_cap_rank"])
        self.assertIsNone(result["market_cap_rank_as_of_ms"])
        self.assertEqual(result["market_cap_snapshot_as_of_ms"], 1_800_000_000_000)
        self.assertTrue(result["market_cap_top10_exclusion_verified"])
        self.assertTrue(result["ranking_eligible"])

    def test_unknown_rank_without_verified_top10_exclusion_fails_closed(self):
        result = _score_v3(
            complete_metrics(), data_quality_passed=True,
            market_cap_rank=None, market_cap_as_of_ms=1_800_000_000_000,
            now_ms=1_800_000_000_000,
        )
        self.assertEqual(result["status"], "universe_unverified")
        self.assertFalse(result["ranking_eligible"])

    def test_stale_market_cap_rank_fails_closed(self):
        result = score_altcoin_anomaly_v3(
            complete_metrics(),
            data_quality_passed=True,
            market_cap_rank=11,
            market_cap_as_of_ms=1_700_000_000_000,
            now_ms=1_800_000_000_000,
        )
        self.assertEqual(result["status"], "universe_unverified")
        self.assertIsNone(result["core_score"])

    def test_invalid_taker_ratio_rejected(self):
        metrics = complete_metrics()
        metrics["taker_buy_ratio"] = 1.2
        with self.assertRaises(ValueError):
            score_altcoin_anomaly_v3(metrics)

    def test_nonfinite_metric_rejected(self):
        metrics = complete_metrics()
        metrics["spread_bps"] = float("nan")
        with self.assertRaises(ValueError):
            score_altcoin_anomaly_v3(metrics)


if __name__ == "__main__":
    unittest.main()
