import unittest

from backend.market_data.binance_v3_universe import (
    MAX_CANDIDATES,
    discover_v3_candidate_universe,
)

NOW = 1_800_000_000_000


def contract(symbol):
    return {
        "symbol": symbol,
        "base_asset": symbol[:-4],
        "status": "TRADING",
        "contract_type": "PERPETUAL",
        "quote_asset": "USDT",
        "underlying_type": "COIN",
        "is_perpetual_usdt": True,
        "tradable": True,
    }


def metadata(records=None, timestamp=NOW):
    return {
        "status": "success",
        "timestamp_ms": timestamp,
        "data": records if records is not None else [
            contract("ABCUSDT"),
            contract("XYZUSDT"),
            contract("BTCUSDT"),
            contract("ETHUSDT"),
            {
                **contract("SPOTLIKEUSDT"),
                "tradable": False,
            },
        ],
    }


def tickers():
    return {
        "status": "success",
        "data": [
            {"symbol": "ABCUSDT", "quote_volume": 1000.0, "price_change_percent": 3.0, "last_price": 1.0},
            {"symbol": "XYZUSDT", "quote_volume": 3000.0, "price_change_percent": -2.0, "last_price": 2.0},
            {"symbol": "BTCUSDT", "quote_volume": 1_000_000.0, "price_change_percent": 1.0, "last_price": 50_000.0},
            {"symbol": "ETHUSDT", "quote_volume": 500_000.0, "price_change_percent": 1.0, "last_price": 2_000.0},
            {"symbol": "SPOTLIKEUSDT", "quote_volume": 9000.0, "price_change_percent": 1.0, "last_price": 1.0},
        ],
    }


class V3CandidateUniverseTests(unittest.TestCase):
    def discover(self, **kwargs):
        return discover_v3_candidate_universe(
            metadata_fetcher=kwargs.pop("metadata_fetcher", lambda: metadata()),
            ticker_fetcher=kwargs.pop("ticker_fetcher", lambda: tickers()),
            clock_ms=kwargs.pop("clock_ms", lambda: NOW),
            **kwargs,
        )

    def test_selects_highest_volume_verified_perpetuals_and_excludes_benchmarks(self):
        result = self.discover(limit=2)
        self.assertEqual(result["status"], "success")
        self.assertEqual([item["symbol"] for item in result["candidates"]], ["XYZUSDT", "ABCUSDT"])
        self.assertEqual(result["selection"], "top_24h_quote_volume_among_verified_trading_usdt_perpetuals")
        self.assertEqual(result["market_cap_filter_status"], "not_evaluated")
        self.assertTrue(result["market_cap_exclusion_required_before_scoring"])
        self.assertFalse(result["scoring_allowed"])
        self.assertFalse(result["trading_enabled"])

    def test_minimum_quote_volume_filter(self):
        result = self.discover(min_quote_volume_usdt=2000)
        self.assertEqual([item["symbol"] for item in result["candidates"]], ["XYZUSDT"])

    def test_stale_exchange_info_fails_closed(self):
        result = self.discover(metadata_fetcher=lambda: metadata(timestamp=NOW - 300_001))
        self.assertEqual(result["status"], "stale")
        self.assertEqual(result["candidates"], [])
        self.assertFalse(result["scoring_allowed"])

    def test_missing_metadata_fails_closed_and_preserves_safe_source_reason(self):
        result = self.discover(
            metadata_fetcher=lambda: {
                "status": "error",
                "message": "HTTP 请求失败：451",
                "data": [],
            }
        )
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["source_message"], "HTTP 请求失败：451")

    def test_invalid_ticker_record_fails_closed(self):
        bad = tickers()
        bad["data"][0]["quote_volume"] = True
        result = self.discover(ticker_fetcher=lambda: bad)
        self.assertEqual(result["status"], "invalid_data")
        self.assertEqual(result["candidates"], [])

    def test_duplicate_ticker_symbol_fails_closed(self):
        bad = tickers()
        bad["data"].append(dict(bad["data"][0]))
        result = self.discover(ticker_fetcher=lambda: bad)
        self.assertEqual(result["status"], "invalid_data")

    def test_invalid_base_asset_is_not_eligible(self):
        bad = metadata()
        bad["data"][0]["base_asset"] = None
        result = self.discover(metadata_fetcher=lambda: bad)
        self.assertNotIn("ABCUSDT", [item["symbol"] for item in result["candidates"]])

    def test_candidate_limit_is_bounded(self):
        with self.assertRaises(ValueError):
            self.discover(limit=MAX_CANDIDATES + 1)

    def test_collection_duration_is_bounded(self):
        times = iter([NOW, NOW + 300_001])
        result = self.discover(clock_ms=lambda: next(times))
        self.assertEqual(result["status"], "stale")
        self.assertEqual(result["candidates"], [])


if __name__ == "__main__":
    unittest.main()
