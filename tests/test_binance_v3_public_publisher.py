import copy
import json
import os
from pathlib import Path
import tempfile
import unittest

from deploy.binance_v3_public_publisher import PublishBlocked, publish_v3_snapshot


NOW = 1_800_000_000_000


def source_fixture():
    return {
        "schema_version": 3, "model_version": "3.0", "status": "success",
        "scanned_at": "2026-12-29T00:00:00+00:00",
        "generated_at_ms": NOW - 1000, "snapshot_age_ms": 1000,
        "candidate_count": 1, "result_count": 1, "ranking_eligible_count": 1,
        "watchlist_count": 0, "excluded_count": 0,
        "research_only": True, "trading_enabled": False, "ranking_enabled": False,
        "production_ranking_enabled": False, "alerts_enabled": False,
        "results": [{
            "symbol": "ABCUSDT", "status": "success",
            "market_cap": {"mapping_status": "verified", "rank": 120,
                           "snapshot_as_of_ms": NOW - 2000, "verified_top10_exclusion": True},
            "market": {"last_price": 1.2, "price_change_24h_percent": 12.5,
                       "quote_volume_24h_usdt": 1000000},
            "metrics": {"taker_buy_ratio": 0.7},
            "data_quality": {"passed": True, "status": "passed", "failures": [], "warnings": []},
            "score": {"version": "3.0", "status": "success", "core_score": 55.0,
                      "ranking_eligible": True, "data_quality_passed": True},
            "direction": {"target_direction": "up"},
            "admission": "ranked", "shadow_eligible": True,
        }],
    }


def blocked_unmapped_fixture():
    source = source_fixture()
    row = source["results"][0]
    row["status"] = "blocked"
    row["market_cap"] = {
        "mapping_status": "unmapped", "rank": None,
        "snapshot_as_of_ms": NOW - 2000, "verified_top10_exclusion": False,
    }
    row["score"] = {
        "version": "3.0", "status": "blocked", "core_score": None,
        "ranking_eligible": False, "data_quality_passed": True,
    }
    row["admission"] = "incomplete"
    row["shadow_eligible"] = False
    source["ranking_eligible_count"] = 0
    return source


class V3PublicPublisherTests(unittest.TestCase):
    def _publish(self, source):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        source_path = root / "stage.json"
        target_dir = root / "public"
        target_dir.mkdir()
        target_path = target_dir / "altcoin-research-v3.json"
        source_path.write_text(json.dumps(source), encoding="utf-8")
        result = publish_v3_snapshot(
            source_path, target_path, now_ms=NOW, expected_source_uid=os.getuid()
        )
        return result, json.loads(target_path.read_text(encoding="utf-8"))

    def test_publishes_verified_snapshot(self):
        result, published = self._publish(source_fixture())
        self.assertEqual(result["status"], "published")
        self.assertEqual(published["ranking_eligible_count"], 1)

    def test_preserves_unmapped_candidate_only_as_explicitly_blocked(self):
        result, published = self._publish(blocked_unmapped_fixture())
        self.assertEqual(result["status"], "published")
        row = published["results"][0]
        self.assertEqual(row["market_cap"]["mapping_status"], "unmapped")
        self.assertEqual(row["status"], "blocked")
        self.assertFalse(row["score"]["ranking_eligible"])
        self.assertFalse(row["shadow_eligible"])
        self.assertEqual(row["admission"], "incomplete")
        self.assertEqual(published["ranking_eligible_count"], 0)

    def test_accepts_unmapped_row_when_score_object_is_absent(self):
        source = blocked_unmapped_fixture()
        source["results"][0]["score"] = {"ranking_eligible": False, "data_quality_passed": True}
        result, published = self._publish(source)
        self.assertEqual(result["status"], "published")
        self.assertEqual(published["results"][0]["market_cap"]["mapping_status"], "unmapped")
        self.assertFalse(published["results"][0]["score"]["ranking_eligible"])

    def test_rejects_unmapped_candidate_marked_successful(self):
        source = blocked_unmapped_fixture()
        row = source["results"][0]
        row["status"] = "success"
        row["score"]["status"] = "success"
        with self.assertRaises(PublishBlocked):
            self._publish(source)

    def test_rejects_unmapped_candidate_with_ranking_eligibility(self):
        source = blocked_unmapped_fixture()
        row = source["results"][0]
        row["score"]["ranking_eligible"] = True
        with self.assertRaises(PublishBlocked):
            self._publish(source)

    def test_rejects_verified_candidate_without_top10_exclusion_proof(self):
        source = source_fixture()
        source["results"][0]["market_cap"]["verified_top10_exclusion"] = False
        with self.assertRaises(PublishBlocked):
            self._publish(source)


if __name__ == "__main__":
    unittest.main()
