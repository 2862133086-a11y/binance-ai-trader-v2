import os
import tempfile
import unittest
from pathlib import Path

from backend.market_data.v3_public_snapshot import build_v3_public_snapshot, write_v3_public_snapshot


NOW = 1_800_000_000_000


def fixture():
    score = {
        "version": "3.0", "status": "success", "core_score": 55.0,
        "core_max_score": 100.0, "auxiliary_score": 12.0,
        "auxiliary_max_score": 20.0, "total_score": 67.0,
        "total_max_score": 120.0, "core_admission": "ranked",
        "ranking_eligible": True, "data_quality_passed": True,
        "component_scores": {"core": {"volume_same_utc_slot": 10.0}, "auxiliary": {}},
    }
    return {
        "status": "success", "generated_at_ms": NOW - 1000,
        "research_only": True, "trading_enabled": False,
        "ranking_enabled": False, "production_ranking_enabled": False,
        "alerts_enabled": False, "all_market_cap_mappings_verified": True,
        "market_cap_filter_status": "passed",
        "market_cap_exclusion_required_before_scoring": False,
        "market_cap_filter": {
            "status": "success", "all_market_cap_mappings_verified": True,
            "candidates": [{
                "symbol": "ABCUSDT", "last_price": 1.2,
                "price_change_24h_percent": 12.5, "quote_volume_24h_usdt": 1000000,
                "market_cap_mapping_status": "verified", "market_cap_rank": 120,
                "market_cap_snapshot_as_of_ms": NOW - 2000,
                "market_cap_top10_exclusion_verified": True, "market_cap_scoring_eligible": True,
            }],
        },
        "collection": {
            "status": "success",
            "results": {"ABCUSDT": {
                "status": "success",
                "assembled": {"status": "success", "metrics": {
                    "taker_buy_ratio": 0.7, "private_unapproved_field": "secret"
                }},
                "data_quality": {"status": "passed", "data_quality_passed": True,
                                 "missing_data_filled": False, "automatic_repair": False,
                                 "failures": [], "warnings": []},
            }},
        },
        "shadow_scoring": {"results": {"ABCUSDT": {
            "score": score, "direction_context": {"target_direction": "up"},
            "shadow_eligible": True,
        }}},
    }


class V3PublicSnapshotTests(unittest.TestCase):
    def test_verified_quality_passed_candidate_can_be_eligible(self):
        result = build_v3_public_snapshot(fixture(), now_ms=NOW)
        row = result["results"][0]
        self.assertEqual(result["schema_version"], 3)
        self.assertTrue(row["score"]["ranking_eligible"])
        self.assertEqual(row["score"]["core_score"], 55.0)
        self.assertEqual(row["score"]["auxiliary_score"], 12.0)
        self.assertEqual(row["score"]["total_score"], 67.0)
        self.assertNotIn("private_unapproved_field", row["metrics"])
        self.assertFalse(result["ranking_enabled"])
        self.assertFalse(result["trading_enabled"])

    def test_quality_failure_blocks_ranking(self):
        source = fixture()
        source["collection"]["results"]["ABCUSDT"]["data_quality"]["data_quality_passed"] = False
        result = build_v3_public_snapshot(source, now_ms=NOW)
        self.assertFalse(result["results"][0]["score"]["ranking_eligible"])
        self.assertFalse(result["results"][0]["data_quality"]["passed"])

    def test_unverified_mapping_blocks_ranking(self):
        source = fixture()
        source["market_cap_filter"]["candidates"][0]["market_cap_mapping_status"] = "unverified"
        result = build_v3_public_snapshot(source, now_ms=NOW)
        self.assertFalse(result["results"][0]["score"]["ranking_eligible"])


    def test_unmapped_candidate_does_not_block_other_rows_or_envelope(self):
        source = fixture()
        candidate = source["market_cap_filter"]["candidates"][0]
        candidate.update({
            "market_cap_mapping_status": "unmapped",
            "market_cap_rank": None,
            "market_cap_top10_exclusion_verified": False,
            "market_cap_scoring_eligible": False,
        })
        source["all_market_cap_mappings_verified"] = False
        source["market_cap_filter"]["all_market_cap_mappings_verified"] = False
        result = build_v3_public_snapshot(source, now_ms=NOW)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["result_count"], 1)
        row = result["results"][0]
        self.assertEqual(row["status"], "blocked")
        self.assertEqual(row["market_cap"]["mapping_status"], "unmapped")
        self.assertFalse(row["score"]["ranking_eligible"])
        self.assertEqual(result["ranking_eligible_count"], 0)
        self.assertFalse(result["ranking_enabled"])
        self.assertFalse(result["trading_enabled"])

    def test_partial_collection_publishes_only_individually_valid_candidates(self):
        source = fixture()
        source["status"] = "partial"
        source["collection"]["status"] = "partial"
        source["collection"]["ready_count"] = 1
        source["market_cap_filter"]["candidates"].append({
            "symbol": "XYZUSDT", "last_price": 2.4,
            "price_change_24h_percent": -3.0, "quote_volume_24h_usdt": 2000000,
            "market_cap_mapping_status": "verified", "market_cap_rank": 180,
            "market_cap_snapshot_as_of_ms": NOW - 2000,
            "market_cap_top10_exclusion_verified": True, "market_cap_scoring_eligible": True,
        })
        source["collection"]["results"]["XYZUSDT"] = {
            "status": "incomplete",
            "assembled": {"status": "incomplete", "metrics": None},
            "data_quality": {
                "status": "failed", "data_quality_passed": False,
                "missing_data_filled": False, "automatic_repair": False,
                "failures": [{"adapter": "multi_timeframe", "code": "stale_5m_candle"}],
                "warnings": [],
            },
        }
        result = build_v3_public_snapshot(source, now_ms=NOW)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["result_count"], 2)
        rows = {row["symbol"]: row for row in result["results"]}
        self.assertTrue(rows["ABCUSDT"]["score"]["ranking_eligible"])
        self.assertEqual(rows["XYZUSDT"]["status"], "blocked")
        self.assertFalse(rows["XYZUSDT"]["data_quality"]["passed"])
        self.assertFalse(rows["XYZUSDT"]["score"]["ranking_eligible"])
        self.assertEqual(result["ranking_eligible_count"], 1)
        self.assertFalse(result["ranking_enabled"])
        self.assertFalse(result["trading_enabled"])

    def test_partial_collection_with_inconsistent_ready_count_fails_closed(self):
        source = fixture()
        source["status"] = "partial"
        source["collection"]["status"] = "partial"
        source["collection"]["ready_count"] = 0
        result = build_v3_public_snapshot(source, now_ms=NOW)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["results"], [])

    def test_stale_snapshot_fails_closed_without_rows(self):
        source = fixture()
        source["generated_at_ms"] = NOW - 700_000
        result = build_v3_public_snapshot(source, now_ms=NOW)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["results"], [])

    def test_public_nested_fields_are_strictly_allowlisted(self):
        source = fixture()
        score = source["shadow_scoring"]["results"]["ABCUSDT"]["score"]
        score["component_scores"]["core"]["unapproved"] = 99
        source["shadow_scoring"]["results"]["ABCUSDT"]["direction_context"]["internal_secret"] = "do-not-publish"
        source["collection"]["results"]["ABCUSDT"]["data_quality"]["warnings"] = ["safe_code", "private message with spaces"]
        result = build_v3_public_snapshot(source, now_ms=NOW)
        row = result["results"][0]
        self.assertNotIn("unapproved", row["score"]["component_scores"]["core"])
        self.assertNotIn("internal_secret", row["direction"])
        self.assertEqual(row["data_quality"]["warnings"], ["safe_code"])

    def test_public_writer_is_atomic_and_world_readable(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "public.json"
            result = write_v3_public_snapshot(fixture(), output, now_ms=NOW)
            stored = __import__("json").loads(output.read_text())
            self.assertEqual(stored, result)
            self.assertEqual(os.stat(output).st_mode & 0o777, 0o644)
            self.assertFalse(list(Path(directory).glob("*.tmp")))

    def test_public_writer_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "target.json"
            target.write_text("{}")
            link = Path(directory) / "public.json"
            link.symlink_to(target)
            with self.assertRaises(ValueError):
                write_v3_public_snapshot(fixture(), link, now_ms=NOW)

    def test_watchlist_and_excluded_remain_not_eligible(self):
        source = fixture()
        score = source["shadow_scoring"]["results"]["ABCUSDT"]["score"]
        score.update(core_score=45.0, core_admission="watchlist", ranking_eligible=False)
        result = build_v3_public_snapshot(source, now_ms=NOW)
        row = result["results"][0]
        self.assertEqual(row["admission"], "watchlist")
        self.assertFalse(row["score"]["ranking_eligible"])


if __name__ == "__main__":
    unittest.main()
