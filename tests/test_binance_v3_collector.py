import math
import unittest

from backend.market_data.binance_v3_collector import (
    V3BinancePublicCollector,
    fetch_binance_premium_index,
    fetch_binance_funding_info,
)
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
            "symbol": symbol if self.symbol == "*" else self.symbol,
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
        "markPrice": "100.01",
        "indexPrice": "100.00",
    }


def fake_funding_info(symbol):
    return {
        "symbol": symbol,
        "adjustedFundingRateCap": "0.02",
        "adjustedFundingRateFloor": "-0.02",
        "fundingIntervalHours": 8,
        "updateTime": NOW - 1000,
    }


class FakeResponse:
    def __init__(self, payload):
        import json
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.payload


class V3BinancePublicCollectorTests(unittest.TestCase):
    def build_collector(self, *, depth_available=True, depth_symbol="ABCUSDT"):
        return V3BinancePublicCollector(
            kline_provider=FakeKlineProvider(),
            depth_client=FakeDepthClient(depth_symbol, depth_available),
            oi_fetcher=fake_oi_fetcher,
            premium_index_fetcher=fake_premium,
            funding_info_fetcher=fake_funding_info,
            clock_ms=lambda: NOW,
        )

    def test_collects_all_ten_adapters_and_passes_quality_gate(self):
        result = self.build_collector().collect_symbol("ABCUSDT")
        self.assertEqual(
            result["status"], "success",
            msg=repr({
                "quality": result["data_quality"],
                "adapters": {key: value.get("status") for key, value in result["adapter_results"].items()},
                "assembled": result["assembled"],
                "fetch_errors": result["fetch_errors"],
            }),
        )
        self.assertEqual(result["data_quality"]["status"], "passed")
        self.assertEqual(set(result["adapter_results"]), set(REQUIRED_ADAPTERS))
        self.assertEqual(result["assembled"]["status"], "success")
        windows = result["window_close_times_ms"]
        self.assertEqual(windows["target_5m"], windows["target_15m"])
        self.assertGreater(windows["target_5m"], 0)
        self.assertTrue(result["research_only"])
        self.assertFalse(result["ranking_enabled"])
        self.assertFalse(result["trading_enabled"])

    def test_order_book_history_is_persisted_and_attached_to_v3_metrics(self):
        class HistoryStore:
            def __init__(self):
                self.recorded = None

            def record(self, payload, *, now_ms):
                self.recorded = (payload, now_ms)
                return {
                    "status": "success",
                    "baseline_timestamp": NOW - 300_000,
                    "metrics": {
                        "order_book_depth_change_percent": 12.5,
                        "spread_change_percent": -4.0,
                        "current_depth_usdt": 20000.0,
                        "current_spread_bps": 2.0,
                        "book_imbalance": 0.1,
                    },
                }

        store = HistoryStore()
        collector = V3BinancePublicCollector(
            kline_provider=FakeKlineProvider(),
            depth_client=FakeDepthClient(),
            oi_fetcher=fake_oi_fetcher,
            premium_index_fetcher=fake_premium,
            funding_info_fetcher=fake_funding_info,
            order_book_history_store=store,
            clock_ms=lambda: NOW,
        )
        result = collector.collect_symbol("ABCUSDT")
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["order_book_history"]["status"], "success")
        self.assertEqual(store.recorded[0]["symbol"], "ABCUSDT")
        self.assertEqual(store.recorded[0]["timestamp"], NOW - 500)
        self.assertEqual(store.recorded[0]["last_update_id"], 12345)
        self.assertEqual(
            result["adapter_results"]["order_book"]["metrics"]["order_book_depth_change_percent"],
            12.5,
        )
        self.assertEqual(
            result["adapter_results"]["order_book"]["historical_status"],
            "success",
        )

    def test_order_book_history_baseline_pending_blocks_v3_quality_gate(self):
        class PendingHistoryStore:
            def record(self, payload, *, now_ms):
                return {"status": "baseline_pending", "metrics": None}

        collector = V3BinancePublicCollector(
            kline_provider=FakeKlineProvider(),
            depth_client=FakeDepthClient(),
            oi_fetcher=fake_oi_fetcher,
            premium_index_fetcher=fake_premium,
            funding_info_fetcher=fake_funding_info,
            order_book_history_store=PendingHistoryStore(),
            clock_ms=lambda: NOW,
        )
        result = collector.collect_symbol("ABCUSDT")
        self.assertEqual(result["order_book_history"]["status"], "baseline_pending")
        self.assertEqual(result["status"], "incomplete")
        self.assertFalse(result["data_quality"]["data_quality_passed"])
        self.assertEqual(result["adapter_results"]["order_book"]["status"], "incomplete")

    def test_missing_target_price_history_fails_closed_without_crashing(self):
        class MissingTarget15mProvider(FakeKlineProvider):
            def fetch_klines_range(self, symbol, interval, start, end, *, limit, max_pages):
                if symbol == "ABCUSDT" and interval == "15m":
                    return {"status": "error", "symbol": symbol, "interval": interval}
                return super().fetch_klines_range(
                    symbol, interval, start, end, limit=limit, max_pages=max_pages
                )

        collector = V3BinancePublicCollector(
            kline_provider=MissingTarget15mProvider(),
            depth_client=FakeDepthClient(),
            oi_fetcher=fake_oi_fetcher,
            premium_index_fetcher=fake_premium,
            funding_info_fetcher=fake_funding_info,
            clock_ms=lambda: NOW,
        )
        result = collector.collect_symbol("ABCUSDT")
        self.assertEqual(result["status"], "incomplete")
        self.assertFalse(result["data_quality"]["data_quality_passed"])
        self.assertEqual(result["adapter_results"]["price"]["status"], "incomplete")
        self.assertEqual(result["adapter_results"]["open_interest"]["status"], "success")
        self.assertEqual(result["adapter_results"]["ma_trend"]["status"], "success")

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

    def test_premium_index_uses_official_public_endpoint_and_verifies_symbol(self):
        seen = {}
        def opener(url, timeout):
            seen["url"] = url
            seen["timeout"] = timeout
            return FakeResponse({"symbol": "ABCUSDT", "lastFundingRate": "0.0001", "time": NOW, "nextFundingTime": NOW + 1000})

        result = fetch_binance_premium_index("ABCUSDT", opener=opener)
        self.assertEqual(result["symbol"], "ABCUSDT")
        self.assertIn("/fapi/v1/premiumIndex?symbol=ABCUSDT", seen["url"])
        self.assertEqual(seen["timeout"], 10)

    def test_funding_info_uses_official_public_endpoint_and_verifies_symbol(self):
        seen = {}
        def opener(url, timeout):
            seen["url"] = url
            seen["timeout"] = timeout
            return FakeResponse([{
                "symbol": "ABCUSDT",
                "adjustedFundingRateCap": "0.02",
                "adjustedFundingRateFloor": "-0.02",
                "fundingIntervalHours": 1,
                "updateTime": NOW,
            }])

        result = fetch_binance_funding_info("ABCUSDT", opener=opener)
        self.assertEqual(result["symbol"], "ABCUSDT")
        self.assertIn("/fapi/v1/fundingInfo", seen["url"])
        self.assertEqual(seen["timeout"], 10)

    def test_funding_info_rejects_missing_symbol(self):
        def opener(url, timeout):
            return FakeResponse([])
        with self.assertRaises(ValueError):
            fetch_binance_funding_info("ABCUSDT", opener=opener)

    def test_premium_index_rejects_wrong_symbol(self):
        def opener(url, timeout):
            return FakeResponse({"symbol": "OTHERUSDT"})
        with self.assertRaises(ValueError):
            fetch_binance_premium_index("ABCUSDT", opener=opener)

    def test_symbol_must_be_normalized_usdt_pair(self):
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

    def test_batch_reuses_btc_eth_benchmarks_once(self):
        collector = self.build_collector(depth_symbol="*")
        result = collector.collect_symbols(["ABCUSDT", "XYZUSDT"])
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["ready_count"], 2)
        self.assertEqual(set(result["results"]), {"ABCUSDT", "XYZUSDT"})
        self.assertTrue(all(item["status"] == "success" for item in result["results"].values()))
        calls = collector.kline_provider.calls
        self.assertEqual(len(calls), 9)
        benchmark_calls = [
            call for call in calls if call[0] in ("BTCUSDT", "ETHUSDT")
        ]
        self.assertEqual(len(benchmark_calls), 3)

    def test_batch_rejects_duplicates_and_more_than_twenty_symbols(self):
        collector = self.build_collector(depth_symbol="*")
        with self.assertRaises(ValueError):
            collector.collect_symbols(["ABCUSDT", "ABCUSDT"])
        with self.assertRaises(ValueError):
            collector.collect_symbols([f"COIN{index}USDT" for index in range(21)])


if __name__ == "__main__":
    unittest.main()
