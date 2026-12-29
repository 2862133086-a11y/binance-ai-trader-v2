import json
import tempfile
import unittest
from pathlib import Path

from backend.strategy.altcoin_v3_shadow_comparison import (
    build_comparison_report,
    load_v2_observations,
    load_v3_observations,
)


def v2_record(symbol="ABCUSDT", timestamp=1_800_000_000_000, eligible=True):
    return {
        "scanned_at": "2026-12-29T00:00:00+00:00",
        "result": {
            "results": [{
                "status": "success",
                "symbol": symbol,
                "market_context": {"underlying_type": "COIN"},
                "anomaly_v2": {
                    "model_version": "2.2",
                    "status": "success",
                    "source_timestamps_ms": {"price_volume": timestamp},
                    "anomaly_score": 82.5,
                    "ranking_eligible": eligible,
                    "direction": "up",
                    "data_quality_grade": "B",
                },
            }]
        },
    }


def v3_record(symbol="ABCUSDT", timestamp=1_800_000_000_000, eligible=True):
    return {
        "status": "success",
        "market_cap_filter_status": "passed",
        "collection": {
            "results": {
                symbol: {
                    "status": "success",
                    "window_close_times_ms": {"target_5m": timestamp},
                }
            }
        },
        "shadow_scoring": {
            "results": {
                symbol: {
                    "status": "success",
                    "score": {
                        "core_score": 72.0,
                        "auxiliary_score": 12.0,
                        "total_score": 84.0,
                        "ranking_eligible": eligible,
                        "market_cap_rank": 25,
                    },
                    "shadow_eligible": eligible,
                    "direction_context": {"target_direction": "up"},
                }
            }
        },
    }


class V2V3ShadowComparisonTests(unittest.TestCase):
    def _write_jsonl(self, directory, name, records):
        path = Path(directory) / name
        path.write_text(
            "".join(json.dumps(record) + "\\n" for record in records),
            encoding="utf-8",
        )
        return str(path)

    def test_pairs_only_same_symbol_and_exact_closed_5m_timestamp(self):
        timestamp = 1_800_000_000_000
        with tempfile.TemporaryDirectory() as directory:
            v2_path = self._write_jsonl(directory, "v2.jsonl", [
                v2_record(timestamp=timestamp),
                v2_record(symbol="XYZUSDT", timestamp=timestamp),
            ])
            v3_path = self._write_jsonl(directory, "v3.jsonl", [
                v3_record(timestamp=timestamp),
                v3_record(symbol="ABCUSDT", timestamp=timestamp + 300_000),
            ])
            v2, v2_stats = load_v2_observations([v2_path])
            v3, v3_stats = load_v3_observations([v3_path])
            report = build_comparison_report(v2, v3, v2_stats=v2_stats, v3_stats=v3_stats)

        self.assertEqual(report["summary"]["matched_pair_count"], 1)
        self.assertEqual(report["summary"]["v2_only_observation_count"], 1)
        self.assertEqual(report["summary"]["v3_only_observation_count"], 1)
        self.assertEqual(report["pairs"][0]["v2_2"]["score"], 82.5)
        self.assertEqual(report["pairs"][0]["v3_shadow"]["core_score"], 72.0)
        self.assertEqual(report["matching_policy"]["timestamp_tolerance_ms"], 0)
        self.assertFalse(report["trading_enabled"])

    def test_ineligible_v2_and_v3_scores_remain_null_or_ineligible(self):
        timestamp = 1_800_000_000_000
        with tempfile.TemporaryDirectory() as directory:
            v2_path = self._write_jsonl(directory, "v2.jsonl", [
                v2_record(timestamp=timestamp, eligible=False),
            ])
            v3_path = self._write_jsonl(directory, "v3.jsonl", [
                v3_record(timestamp=timestamp, eligible=False),
            ])
            v2, _ = load_v2_observations([v2_path])
            v3, _ = load_v3_observations([v3_path])
            report = build_comparison_report(v2, v3)

        pair = report["pairs"][0]
        self.assertIsNone(pair["v2_2"]["score"])
        self.assertFalse(pair["v2_2"]["ranking_eligible"])
        self.assertIsNone(pair["v3_shadow"]["core_score"] if not pair["v3_shadow"]["shadow_eligible"] else None)
        self.assertFalse(pair["v3_shadow"]["shadow_eligible"])

    def test_duplicate_symbol_timestamp_is_counted_and_first_record_kept(self):
        timestamp = 1_800_000_000_000
        with tempfile.TemporaryDirectory() as directory:
            path = self._write_jsonl(directory, "v2.jsonl", [
                v2_record(timestamp=timestamp),
                v2_record(timestamp=timestamp),
            ])
            observations, stats = load_v2_observations([path])
        self.assertEqual(len(observations), 1)
        self.assertEqual(stats["duplicate_observations"], 1)

    def test_v3_unverified_market_cap_cycle_is_not_used(self):
        record = v3_record()
        record["market_cap_filter_status"] = "unverified"
        with tempfile.TemporaryDirectory() as directory:
            path = self._write_jsonl(directory, "v3.jsonl", [record])
            observations, _ = load_v3_observations([path])
        self.assertEqual(observations, {})


if __name__ == "__main__":
    unittest.main()
