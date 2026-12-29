import unittest
from datetime import datetime, timezone

from backend.market_data.binance_v3_research_pipeline import (
    run_v3_research_collection_cycle,
)

NOW = 1_800_000_000_000
UPDATED = datetime.fromtimestamp(NOW / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def universe(symbols=("ABCUSDT", "XYZUSDT"), status="success"):
    return {
        "status": status,
        "candidates": [
            {"symbol": symbol, "base_asset": symbol[:-4].upper()}
            for symbol in symbols
        ],
        "market_cap_filter_status": "not_evaluated",
        "market_cap_exclusion_required_before_scoring": True,
        "scoring_allowed": False,
    }


def snapshot():
    symbols = [
        ("bitcoin", "BTC"), ("ethereum", "ETH"), ("tether", "USDT"),
        ("binancecoin", "BNB"), ("ripple", "XRP"), ("usd-coin", "USDC"),
        ("solana", "SOL"), ("tron", "TRX"), ("dogecoin", "DOGE"),
        ("cardano", "ADA"), ("abc-coin", "ABC"), ("xyz-coin", "XYZ"),
    ]
    coins = []
    for index, (coin_id, symbol) in enumerate(symbols, start=1):
        rank = index if index <= 10 else (11 if symbol == "ABC" else 50)
        coins.append({
            "id": coin_id,
            "symbol": symbol,
            "market_cap_rank": rank,
            "market_cap_usd": float(1_000_000_000 - rank),
            "last_updated_ms": NOW,
        })
    return {
        "source": "coingecko",
        "fetched_at_ms": NOW,
        "coins": coins,
    }


class FakeCollector:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = []

    def collect_symbols(self, symbols):
        self.calls.append(list(symbols))
        if self.error:
            raise self.error
        result = dict(self.result or {"status": "success", "ready_count": len(symbols)})
        ready = result.get("ready_count", 0)
        result.setdefault("symbol_count", len(symbols))
        result.setdefault("research_only", True)
        result.setdefault("ranking_enabled", False)
        result.setdefault("trading_enabled", False)
        result.setdefault(
            "results",
            {
                symbol: {"status": "success" if index < ready else "incomplete"}
                for index, symbol in enumerate(symbols)
            },
        )
        return result


class V3ResearchCollectionPipelineTests(unittest.TestCase):
    def run_cycle(self, collector, **kwargs):
        kwargs.setdefault("market_cap_snapshot_fetcher", snapshot)
        kwargs.setdefault("clock_ms", lambda: NOW)
        return run_v3_research_collection_cycle(collector, **kwargs)

    def test_happy_path_applies_top10_gate_before_collection(self):
        collector = FakeCollector()
        result = self.run_cycle(
            collector,
            universe_discoverer=lambda **kwargs: universe(),
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(collector.calls, [["ABCUSDT", "XYZUSDT"]])
        self.assertEqual(result["candidate_count"], 2)
        self.assertEqual(result["ready_count"], 2)
        self.assertEqual(result["market_cap_filter_status"], "passed")
        self.assertTrue(result["all_market_cap_mappings_verified"])
        self.assertFalse(result["scoring_allowed"])
        self.assertFalse(result["scoring_invoked"])
        self.assertTrue(result["shadow_scoring_allowed"])
        self.assertTrue(result["shadow_scoring_invoked"])
        self.assertEqual(result["shadow_scoring"]["blocked_count"], 2)
        self.assertFalse(result["production_ranking_enabled"])
        self.assertFalse(result["ranking_enabled"])
        self.assertFalse(result["trading_enabled"])

    def test_top10_asset_is_removed_before_collector(self):
        collector = FakeCollector()
        result = self.run_cycle(
            collector,
            universe_discoverer=lambda **kwargs: universe(("BTCUSDT", "ABCUSDT")),
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(collector.calls, [["ABCUSDT"]])
        self.assertEqual(result["market_cap_filter"]["excluded"][0]["market_cap_rank"], 1)

    def test_missing_coingecko_snapshot_fails_closed_before_collection(self):
        collector = FakeCollector()
        result = self.run_cycle(
            collector,
            universe_discoverer=lambda **kwargs: universe(),
            market_cap_snapshot_fetcher=lambda: {"status": "error"},
        )
        self.assertEqual(result["status"], "error")
        self.assertEqual(collector.calls, [])
        self.assertFalse(result["scoring_allowed"])

    def test_unmapped_candidate_can_be_collected_but_not_scored(self):
        collector = FakeCollector()
        result = self.run_cycle(
            collector,
            universe_discoverer=lambda **kwargs: universe(("UNKNOWNUSDT",)),
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(collector.calls, [["UNKNOWNUSDT"]])
        self.assertFalse(result["all_market_cap_mappings_verified"])
        self.assertEqual(
            result["market_cap_filter"]["candidates"][0]["market_cap_mapping_status"],
            "unmapped",
        )
        self.assertFalse(result["scoring_allowed"])

    def test_all_top10_candidates_do_not_reach_collector(self):
        collector = FakeCollector()
        result = self.run_cycle(
            collector,
            universe_discoverer=lambda **kwargs: universe(("BTCUSDT", "ETHUSDT")),
        )
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(collector.calls, [])
        self.assertEqual(result["market_cap_filter"]["excluded_count"], 2)

    def test_failed_universe_does_not_call_collector(self):
        collector = FakeCollector()
        result = self.run_cycle(
            collector,
            universe_discoverer=lambda **kwargs: {"status": "error"},
        )
        self.assertEqual(result["status"], "error")
        self.assertEqual(collector.calls, [])
        self.assertFalse(result["scoring_allowed"])

    def test_empty_universe_is_incomplete(self):
        collector = FakeCollector()
        result = self.run_cycle(
            collector,
            universe_discoverer=lambda **kwargs: universe(symbols=()),
        )
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(collector.calls, [])

    def test_universe_must_preserve_market_cap_safety_flags(self):
        collector = FakeCollector()
        bad = universe()
        bad["scoring_allowed"] = True
        result = self.run_cycle(
            collector,
            universe_discoverer=lambda **kwargs: bad,
        )
        self.assertEqual(result["status"], "invalid_data")
        self.assertEqual(collector.calls, [])

    def test_invalid_and_duplicate_symbols_fail_closed(self):
        collector = FakeCollector()
        for symbols in (("abcusdt",), ("ABCUSDT", "ABCUSDT")):
            result = self.run_cycle(
                collector,
                universe_discoverer=lambda **kwargs: universe(symbols=symbols),
            )
            self.assertIn(result["status"], ("invalid_data", "error"))
        self.assertEqual(collector.calls, [])

    def test_candidate_batch_over_twenty_is_rejected(self):
        collector = FakeCollector()
        symbols = tuple(f"COIN{index}USDT" for index in range(21))
        result = self.run_cycle(
            collector,
            universe_discoverer=lambda **kwargs: universe(symbols=symbols),
        )
        self.assertEqual(result["status"], "invalid_data")
        self.assertEqual(collector.calls, [])

    def test_partial_collection_is_reported(self):
        collector = FakeCollector({"status": "partial", "ready_count": 1})
        result = self.run_cycle(
            collector,
            universe_discoverer=lambda **kwargs: universe(),
        )
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["ready_count"], 1)

    def test_collector_exception_is_reported(self):
        collector = FakeCollector(error=RuntimeError("depth unavailable"))
        result = self.run_cycle(
            collector,
            universe_discoverer=lambda **kwargs: universe(),
        )
        self.assertEqual(result["status"], "error")
        self.assertIn("depth unavailable", result["reason"])

    def test_invalid_ready_count_is_rejected(self):
        collector = FakeCollector({"status": "success", "ready_count": 3})
        result = self.run_cycle(
            collector,
            universe_discoverer=lambda **kwargs: universe(),
        )
        self.assertEqual(result["status"], "invalid_data")

    def test_collector_cannot_enable_trading_or_ranking(self):
        collector = FakeCollector({
            "status": "success",
            "ready_count": 2,
            "trading_enabled": True,
        })
        result = self.run_cycle(
            collector,
            universe_discoverer=lambda **kwargs: universe(),
        )
        self.assertEqual(result["status"], "invalid_data")
        self.assertFalse(result["trading_enabled"])


if __name__ == "__main__":
    unittest.main()
