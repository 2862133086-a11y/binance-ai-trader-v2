import unittest

from backend.market_data.binance_v3_research_pipeline import (
    run_v3_research_collection_cycle,
)


def universe(symbols=("ABCUSDT", "XYZUSDT"), status="success"):
    return {
        "status": status,
        "candidates": [{"symbol": symbol} for symbol in symbols],
        "market_cap_filter_status": "not_evaluated",
        "market_cap_exclusion_required_before_scoring": True,
        "scoring_allowed": False,
    }


class FakeCollector:
    def __init__(self, result=None, error=None):
        self.result = result or {"status": "success", "ready_count": 2}
        self.error = error
        self.calls = []

    def collect_symbols(self, symbols):
        self.calls.append(list(symbols))
        if self.error:
            raise self.error
        result = dict(self.result)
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
    def test_happy_path_collects_bounded_symbols_without_scoring(self):
        collector = FakeCollector()
        result = run_v3_research_collection_cycle(
            collector,
            universe_discoverer=lambda **kwargs: universe(),
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(collector.calls, [["ABCUSDT", "XYZUSDT"]])
        self.assertEqual(result["candidate_count"], 2)
        self.assertEqual(result["ready_count"], 2)
        self.assertFalse(result["scoring_allowed"])
        self.assertFalse(result["scoring_invoked"])
        self.assertFalse(result["ranking_enabled"])
        self.assertFalse(result["trading_enabled"])

    def test_failed_universe_does_not_call_collector(self):
        collector = FakeCollector()
        result = run_v3_research_collection_cycle(
            collector,
            universe_discoverer=lambda **kwargs: {"status": "error"},
        )
        self.assertEqual(result["status"], "error")
        self.assertEqual(collector.calls, [])
        self.assertFalse(result["scoring_allowed"])

    def test_empty_universe_is_incomplete(self):
        collector = FakeCollector()
        result = run_v3_research_collection_cycle(
            collector,
            universe_discoverer=lambda **kwargs: universe(symbols=()),
        )
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(collector.calls, [])

    def test_universe_must_preserve_market_cap_safety_flags(self):
        collector = FakeCollector()
        bad = universe()
        bad["scoring_allowed"] = True
        result = run_v3_research_collection_cycle(
            collector,
            universe_discoverer=lambda **kwargs: bad,
        )
        self.assertEqual(result["status"], "invalid_data")
        self.assertEqual(collector.calls, [])

    def test_invalid_and_duplicate_symbols_fail_closed(self):
        collector = FakeCollector()
        for symbols in (("abcusdt",), ("ABCUSDT", "ABCUSDT")):
            result = run_v3_research_collection_cycle(
                collector,
                universe_discoverer=lambda **kwargs: universe(symbols=symbols),
            )
            self.assertEqual(result["status"], "invalid_data")
        self.assertEqual(collector.calls, [])

    def test_candidate_batch_over_twenty_is_rejected(self):
        collector = FakeCollector()
        symbols = tuple(f"COIN{index}USDT" for index in range(21))
        result = run_v3_research_collection_cycle(
            collector,
            universe_discoverer=lambda **kwargs: universe(symbols=symbols),
        )
        self.assertEqual(result["status"], "invalid_data")
        self.assertEqual(collector.calls, [])

    def test_partial_collection_is_reported(self):
        collector = FakeCollector({"status": "partial", "ready_count": 1})
        result = run_v3_research_collection_cycle(
            collector,
            universe_discoverer=lambda **kwargs: universe(),
        )
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["ready_count"], 1)

    def test_collector_exception_is_reported(self):
        collector = FakeCollector(error=RuntimeError("depth unavailable"))
        result = run_v3_research_collection_cycle(
            collector,
            universe_discoverer=lambda **kwargs: universe(),
        )
        self.assertEqual(result["status"], "error")
        self.assertIn("depth unavailable", result["reason"])

    def test_invalid_ready_count_is_rejected(self):
        collector = FakeCollector({"status": "success", "ready_count": 3})
        result = run_v3_research_collection_cycle(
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
        result = run_v3_research_collection_cycle(
            collector,
            universe_discoverer=lambda **kwargs: universe(),
        )
        self.assertEqual(result["status"], "invalid_data")
        self.assertFalse(result["trading_enabled"])


if __name__ == "__main__":
    unittest.main()
