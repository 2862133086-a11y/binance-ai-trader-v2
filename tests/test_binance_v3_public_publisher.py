import json
import os
from pathlib import Path
import tempfile
import unittest

from deploy.binance_v3_public_publisher import PublishBlocked, publish_v3_snapshot


NOW = 1_800_000_000_000


def source_fixture():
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
        "collection": {"status": "success", "results": {"ABCUSDT": {
            "status": "success",
            "assembled": {"status": "success", "metrics": {"taker_buy_ratio": 0.7}},
            "data_quality": {"status": "passed", "data_quality_passed": True,
                             "missing_data_filled": False, "automatic_repair": False,
                             "failures": [], "warnings": []},
        }}},
        "shadow_scoring": {"results": {"ABCUSDT": {
            "score": score, "direction_context": {"target_direction": "up"},
            "shadow_eligible": True,
        }}},
    }


class V3PublicPublisherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "latest.json"
        self.public_dir = self.root / "research"
        self.public_dir.mkdir()
        self.public_dir = self.public_dir / "v3"
        self.public_dir.mkdir()
        self.target = self.public_dir / "altcoin-research-v3.json"
        self.write_source(source_fixture())

    def tearDown(self):
        self.temp.cleanup()

    def write_source(self, source):
        self.source.write_text(json.dumps(source), encoding="utf-8")
        os.chmod(self.source, 0o644)

    def test_publishes_only_sanitized_v3_file_atomically(self):
        result = publish_v3_snapshot(self.source, self.target, now_ms=NOW, expected_source_uid=os.getuid())
        self.assertEqual(result["status"], "published")
        self.assertEqual(result["target"], "altcoin-research-v3.json")
        self.assertTrue(self.target.is_file())
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o644)
        public = json.loads(self.target.read_text(encoding="utf-8"))
        self.assertEqual(public["schema_version"], 3)
        self.assertEqual(public["model_version"], "3.0")
        self.assertFalse(public["trading_enabled"])
        self.assertFalse(public["ranking_enabled"])
        self.assertFalse(public["production_ranking_enabled"])
        self.assertEqual(public["results"][0]["score"]["core_score"], 55.0)
        self.assertNotIn("shadow_scoring", public)

    def test_rejects_unsafe_top_level_flags_without_overwriting(self):
        source = source_fixture()
        source["trading_enabled"] = True
        self.write_source(source)
        self.target.write_text("keep-old", encoding="utf-8")
        with self.assertRaises(PublishBlocked):
            publish_v3_snapshot(self.source, self.target, now_ms=NOW, expected_source_uid=os.getuid())
        self.assertEqual(self.target.read_text(encoding="utf-8"), "keep-old")

    def test_rejects_unverified_market_cap_mapping(self):
        source = source_fixture()
        source["results"][0]["market_cap"]["mapping_status"] = "unverified"
        self.write_source(source)
        with self.assertRaises(PublishBlocked):
            publish_v3_snapshot(self.source, self.target, now_ms=NOW, expected_source_uid=os.getuid())
        self.assertFalse(self.target.exists())

    def test_rejects_stale_source_without_overwriting(self):
        source = source_fixture()
        source["generated_at_ms"] = NOW - 700_000
        source["snapshot_age_ms"] = 700_000
        self.write_source(source)
        self.target.write_text("keep-old", encoding="utf-8")
        with self.assertRaises(PublishBlocked):
            publish_v3_snapshot(self.source, self.target, now_ms=NOW, expected_source_uid=os.getuid())
        self.assertEqual(self.target.read_text(encoding="utf-8"), "keep-old")

    def test_rejects_source_symlink(self):
        link = self.root / "latest-link.json"
        link.symlink_to(self.source)
        with self.assertRaises(PublishBlocked):
            publish_v3_snapshot(link, self.target, now_ms=NOW, expected_source_uid=os.getuid())

    def test_rejects_v2_target_path(self):
        wrong = self.public_dir / "altcoin-research.json"
        with self.assertRaises(PublishBlocked):
            publish_v3_snapshot(self.source, wrong, now_ms=NOW, expected_source_uid=os.getuid())

    def test_rejects_target_symlink(self):
        elsewhere = self.root / "other.json"
        elsewhere.write_text("untouched", encoding="utf-8")
        self.target.symlink_to(elsewhere)
        with self.assertRaises(PublishBlocked):
            publish_v3_snapshot(self.source, self.target, now_ms=NOW, expected_source_uid=os.getuid())
        self.assertEqual(elsewhere.read_text(encoding="utf-8"), "untouched")


if __name__ == "__main__":
    unittest.main()
