import math
import unittest

from backend.market_data.binance_v3_collector import (\n    V3BinancePublicCollector,\n    fetch_binance_premium_index,\n)
from backend.strategy.altcoin_anomaly_v3_assembler import REQUIRED_ADAPTERS

NOW = 1_800_000_000_000
INTERVAL_MS = {"5m": 300_000, "15m": 900_000, "1h": 3_600_000}


def make_candles(interval, start, end, symbol):
    step = INTERVAL_MS[interval]
    base = 100.0 if symbol != "BTCUSDT" else 50_000.0
    if symbol == "ETHUSDT":
        base = 2_000.0
    output = []
    for opened in range(start, end + 1, step):
        index = opened // step
        close = base * (1.0 + index * 0.000001 + math.sin(index * 0.17) * 0.0005)
        candle = {
            "open_time": opened,
            "close_time": opened + step - 1,
            "open": close * 0.999,
            "high": close * 1.002,
            "low": close * 0.998,
            "close": close,
            "volume": 1000.0,
            "quote_volume": 100_000.0 + (index % 13) * 100.0,
            "taker_buy_quote_volume": 60_000.0 + (index % 13) * 60.0,
        }
        output.append(candle)
    return output


class FakeKlineProvider:
    def __init__(self):
        self.calls = []

    def fetch_klines_range(self, symbol, interval, start, end, *, limit, max_pages):
        self.calls.append((symbol, interval, start, end, limit, max_pages))
        data = make_candles(interval, start, end, symbol)
        return {
            "status": "success",
            "symbol": symbol,
            "interval": interval,
            "count": len(data),
            "data": data,
        }


class FakeDepthClient:
    def __init__(self, symbol="ABCUSDT", available=True):
        self.symbol = symbol
        self.available = available

    def get_book(self, symbol, *, max_age_ms):
        if not self.available:
            return {"status": "error", "synchronized": False}
        return {
            "status": "success",
            "symbol": self.symbol,
            "synchronized": True,
            "timestamp": NOW - 500,
            "age_ms": 500,
            "last_update_id": 12345,
            "bids": [["99.99", "100"], ["99.98", "100"]],
            "asks": [["100.01", "100"], ["100.02", "100"]],
        }


def fake_oi_fetcher(*, symbol, period, limit):
    latest = (NOW // INTERVAL_MS["15m"]) * INTERVAL_MS["15m"] - INTERVAL_MS["15m"]
    return {
        "status": "success",
        "symbol": symbol,
        "period": period,
        "data": [
            {
                "timestamp": latest - (4 - index) * INTERVAL_MS["15m"],
                "open_interest": 1000.0 + index * 2.0,
            }
            for index in range(5)
        ],
    }


def fake_premium(symbol):
    return {
        "symbol": symbol,
        "lastFundingRate": "0.0001",
        "time": NOW - 500,
        "nextFundingTime": NOW + 3_600_000,
    }


class FakeResponse:\n    def __init__(self, payload):\n        import json\n        self.payload = json.dumps(payload).encode("utf-8")\n\n    def __enter__(self):\n        return self\n\n    def __exit__(self, *args):\n        return False\n\n    def read(self):\n        return self.payload\n\n\nclass V3BinancePublicCollectorTests(unittest.TestCase):
    def build_collector(self, *, depth_available=True, depth_symbol="ABCUSDT"):
        return V3BinancePublicCollector(
            kline_provider=FakeKlineProvider(),
            depth_client=FakeDepthClient(depth_symbol, depth_available),
            oi_fetcher=fake_oi_fetcher,
            premium_index_fetcher=fake_premium,
            clock_ms=lambda: NOW,
        )

    def test_collects_all_ten_adapters_and_passes_quality_gate(self):
        result = self.build_collector().collect_symbol("ABCUSDT")
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["data_quality"]["status"], "passed")
        self.assertEqual(set(result["adapter_results"]), set(REQUIRED_ADAPTERS))
        self.assertEqual(result["assembled"]["status"], "success")
        self.assertTrue(result["research_only"])
        self.assertFalse(result["ranking_enabled"])
        self.assertFalse(result["trading_enabled"])

    def test_missing_depth_book_fails_closed(self):
        result = self.build_collector(depth_available=False).collect_symbol("ABCUSDT")
        self.assertEqual(result["status"], "incomplete")
        self.assertFalse(result["data_quality"]["data_quality_passed"])
        self.assertFalse(result["source_attestations"]["order_book"])
        self.assertEqual(result["adapter_results"]["order_book"]["status"], "incomplete")

    def test_depth_book_for_wrong_symbol_fails_closed(self):
        result = self.build_collector(depth_symbol="OTHERUSDT").collect_symbol("ABCUSDT")
        self.assertEqual(result["status"], "incomplete")
        self.assertFalse(result["source_attestations"]["order_book"])

    def test_premium_index_uses_official_public_endpoint_and_verifies_symbol(self):\n        seen = {}\n        def opener(url, timeout):\n            seen["url"] = url\n            seen["timeout"] = timeout\n            return FakeResponse({"symbol": "ABCUSDT", "lastFundingRate": "0.0001", "time": NOW, "nextFundingTime": NOW + 1000})\n\n        result = fetch_binance_premium_index("ABCUSDT", opener=opener)\n        self.assertEqual(result["symbol"], "ABCUSDT")\n        self.assertIn("/fapi/v1/premiumIndex?symbol=ABCUSDT", seen["url"])\n        self.assertEqual(seen["timeout"], 10)\n\n    def test_premium_index_rejects_wrong_symbol(self):\n        def opener(url, timeout):\n            return FakeResponse({"symbol": "OTHERUSDT"})\n        with self.assertRaises(ValueError):\n            fetch_binance_premium_index("ABCUSDT", opener=opener)\n\n    def test_symbol_must_be_normalized_usdt_pair(self):
        with self.assertRaises(ValueError):
            self.build_collector().collect_symbol("abcusdt")

    def test_collector_fetches_bounded_exact_windows(self):
        collector = self.build_collector()
        collector.collect_symbol("ABCUSDT")
        calls = collector.kline_provider.calls
        self.assertEqual(len(calls), 6)
        expected = {
            ("ABCUSDT", "15m"): 384,
            ("ABCUSDT", "5m"): 4,
            ("ABCUSDT", "1h"): 51,
            ("BTCUSDT", "15m"): 5,
            ("ETHUSDT", "15m"): 5,
            ("BTCUSDT", "1h"): 4,
        }
        for symbol, interval, start, end, limit, pages in calls:
            self.assertEqual((end - start + 1) // INTERVAL_MS[interval], expected[(symbol, interval)])
            self.assertEqual(pages, 1)


if __name__ == "__main__":
    unittest.main()
