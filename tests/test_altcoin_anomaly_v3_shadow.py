import unittest

from backend.strategy.altcoin_anomaly_v3_shadow import build_v3_shadow_scores

NOW = 1_800_000_000_000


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
        "btc_trend": "down",
        "target_direction": "up",
    }


def candidate(**overrides):
    item = {
        "symbol": "ABCUSDT",
        "market_cap_rank": 11,
        "market_cap_data_as_of_ms": NOW,
        "market_cap_mapping_status": "verified",
        "market_cap_scoring_eligible": True,
    }
    item.update(overrides)
    return item


def collection(*, quality_passed=True):
    return {
        "results": {
            "ABCUSDT": {
                "status": "success",
                "data_quality": {"data_quality_passed": quality_passed},
                "assembled": {"status": "success", "metrics": complete_metrics()},
            }
        }
    }


class V3ShadowScoringTests(unittest.TestCase):
    def test_scores_verified_quality_passed_record_without_production_ranking(self):
        result = build_v3_shadow_scores([candidate()], collection(), now_ms=NOW)
        item = result["results"]["ABCUSDT"]
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["scored_count"], 1)
        self.assertEqual(item["score"]["core_score"], 100.0)
        self.assertEqual(item["score"]["auxiliary_score"], 16.0)
        self.assertEqual(item["score"]["total_score"], 116.0)
        self.assertTrue(item["shadow_eligible"])
        self.assertFalse(item["production_ranked"])
        self.assertFalse(result["ranking_enabled"])
        self.assertFalse(result["alerts_enabled"])
        self.assertFalse(result["trading_enabled"])
        self.assertEqual(item["direction_context"]["target_direction"], "up")
        self.assertEqual(item["direction_context"]["btc_trend"], "down")

    def test_verified_alias_without_rank_can_be_scored_using_complete_top10_proof(self):
        item = candidate(
            market_cap_rank=None,
            market_cap_data_as_of_ms=None,
            market_cap_snapshot_as_of_ms=NOW,
            market_cap_top10_exclusion_verified=True,
        )
        result = build_v3_shadow_scores([item], collection(), now_ms=NOW)
        scored = result["results"]["ABCUSDT"]
        self.assertEqual(result["scored_count"], 1)
        self.assertIsNone(scored["score"]["market_cap_rank"])
        self.assertTrue(scored["score"]["market_cap_top10_exclusion_verified"])

    def test_unknown_rank_without_top10_proof_is_counted_as_blocked(self):
        item = candidate(market_cap_rank=None, market_cap_data_as_of_ms=None)
        result = build_v3_shadow_scores([item], collection(), now_ms=NOW)
        self.assertEqual(result["scored_count"], 0)
        self.assertEqual(result["blocked_count"], 1)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["results"]["ABCUSDT"]["reason"], "universe_unverified")

    def test_quality_failure_blocks_scoring_and_never_zero_fills(self):
        result = build_v3_shadow_scores([candidate()], collection(quality_passed=False), now_ms=NOW)
        item = result["results"]["ABCUSDT"]
        self.assertEqual(result["blocked_count"], 1)
        self.assertIsNone(item["score"])
        self.assertEqual(item["reason"], "data_quality_gate_not_passed")

    def test_unverified_coingecko_mapping_blocks_scoring(self):
        item = candidate(market_cap_mapping_status="unmapped", market_cap_scoring_eligible=False)
        result = build_v3_shadow_scores([item], collection(), now_ms=NOW)
        self.assertIsNone(result["results"]["ABCUSDT"]["score"])
        self.assertEqual(result["results"]["ABCUSDT"]["reason"], "coingecko_market_cap_mapping_unverified")

    def test_partial_collection_blocks_failed_symbol_but_scores_ready_symbol(self):
        candidates = [candidate(), {
            "symbol": "XYZUSDT", "market_cap_rank": 50,
            "market_cap_data_as_of_ms": NOW, "market_cap_mapping_status": "verified",
            "market_cap_scoring_eligible": True,
        }]
        records = collection()["results"]
        records["XYZUSDT"] = {"status": "incomplete"}
        result = build_v3_shadow_scores(candidates, {"results": records}, now_ms=NOW)
        self.assertEqual(result["scored_count"], 1)
        self.assertEqual(result["blocked_count"], 1)
        self.assertEqual(result["results"]["XYZUSDT"]["reason"], "collection_not_successful")

    def test_symbol_set_mismatch_fails_closed(self):
        with self.assertRaises(ValueError):
            build_v3_shadow_scores([candidate()], {"results": {}}, now_ms=NOW)

    def test_duplicate_symbols_fail_closed(self):
        with self.assertRaises(ValueError):
            build_v3_shadow_scores([candidate(), candidate()], collection(), now_ms=NOW)


if __name__ == "__main__":
    unittest.main()
