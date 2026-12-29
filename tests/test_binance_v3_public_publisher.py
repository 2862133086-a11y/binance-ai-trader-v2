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
