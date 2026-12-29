import json
import os
import tempfile
import unittest
from datetime import datetime, timezone

from backend.market_data.coingecko_market_cap import (
    CoinGeckoMarketCapProvider,
    filter_v3_candidates_by_market_cap,
    validate_coingecko_market_cap_snapshot,
)

NOW = 1_800_000_000_000
UPDATED = datetime.fromtimestamp(NOW / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def coin(rank, symbol, coin_id=None, updated=UPDATED):
    return {
        "id": coin_id or f"coin-{rank}",
        "symbol": symbol.lower(),
        "market_cap_rank": rank,
        "market_cap": float(1_000_000_000 - rank),
        "last_updated": updated,
    }


def market_payload():
    top = [
        coin(1, "BTC", "bitcoin"),
        coin(2, "ETH", "ethereum"),
        coin(3, "USDT", "tether"),
        coin(4, "BNB", "binancecoin"),
        coin(5, "XRP", "ripple"),
        coin(6, "USDC", "usd-coin"),
        coin(7, "SOL", "solana"),
        coin(8, "TRX", "tron"),
        coin(9, "DOGE", "dogecoin"),
        coin(10, "ADA", "cardano"),
    ]
    return top + [
        coin(11, "ABC", "abc-coin"),
        coin(12, "HOME", "home"),
        coin(13, "BANK", "lorenzo-protocol"),
        coin(14, "SKYAI", "skyai"),
        coin(15, "TRUST", "intuition"),
        coin(16, "PEPE", "pepe"),
        coin(17, "CLO", "yei-finance"),
        coin(50, "XYZ", "xyz-coin"),
    ]


def snapshot():
    records = []
    for item in market_payload():
        from backend.market_data.coingecko_market_cap import _timestamp_ms
        records.append({
            "id": item["id"],
            "symbol": item["symbol"].upper(),
            "market_cap_rank": item["market_cap_rank"],
            "market_cap_usd": item["market_cap"],
            "last_updated_ms": _timestamp_ms(item["last_updated"]),
        })
    return {
        "source": "coingecko",
        "fetched_at_ms": NOW,
        "coins": records,
    }


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.payload


class CoinGeckoMarketCapTests(unittest.TestCase):
    def test_valid_snapshot_has_complete_top10(self):
        result = validate_coingecko_market_cap_snapshot(snapshot(), now_ms=NOW)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["top10_ids"][0], "bitcoin")
        self.assertEqual(len(result["top10"]), 10)

    def test_missing_top10_rank_fails_closed(self):
        bad = market_payload()[1:]
        with self.assertRaises(ValueError):
            from backend.market_data.coingecko_market_cap import _normalize_records
            _normalize_records(bad, NOW)

    def test_stale_top10_record_fails_closed(self):
        bad = snapshot()
        bad["coins"][0]["last_updated_ms"] = NOW - 86_400_001
        with self.assertRaises(ValueError):
            validate_coingecko_market_cap_snapshot(bad, now_ms=NOW)

    def test_future_top10_record_fails_closed(self):
        bad = snapshot()
        bad["coins"][0]["last_updated_ms"] = NOW + 300_001
        with self.assertRaises(ValueError):
            validate_coingecko_market_cap_snapshot(bad, now_ms=NOW)

    def test_top10_symbol_is_excluded_by_base_asset_for_every_contract(self):
        candidates = [
            {"symbol": "BTCUSDT", "base_asset": "BTC"},
            {"symbol": "1000BTCUSDT", "base_asset": "1000BTC"},
            {"symbol": "ABCUSDT", "base_asset": "ABC"},
        ]
        # A malformed contract whose base asset doesn't match the symbol fails closed.
        result = filter_v3_candidates_by_market_cap(candidates[:1] + candidates[2:], snapshot(), now_ms=NOW)
        self.assertEqual(result["status"], "success")
        self.assertEqual([x["symbol"] for x in result["excluded"]], ["BTCUSDT"])
        self.assertEqual([x["symbol"] for x in result["candidates"]], ["ABCUSDT"])
        self.assertEqual(result["candidates"][0]["market_cap_id"], "abc-coin")
        self.assertTrue(result["candidates"][0]["market_cap_scoring_eligible"])

    def test_unmapped_candidate_is_research_only_and_not_scoring_eligible(self):
        result = filter_v3_candidates_by_market_cap(
            [{"symbol": "UNKNOWNUSDT", "base_asset": "UNKNOWN"}],
            snapshot(),
            now_ms=NOW,
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["candidates"][0]["market_cap_mapping_status"], "unmapped")
        self.assertFalse(result["candidates"][0]["market_cap_scoring_eligible"])
        self.assertFalse(result["all_market_cap_mappings_verified"])
        self.assertFalse(result["scoring_allowed"])

    def test_ambiguous_symbol_mapping_is_not_scoring_eligible(self):
        data = snapshot()
        data["coins"].append({
            "id": "abc-other",
            "symbol": "ABC",
            "market_cap_rank": 51,
            "market_cap_usd": 1000.0,
            "last_updated_ms": NOW,
        })
        result = filter_v3_candidates_by_market_cap(
            [{"symbol": "ABCUSDT", "base_asset": "ABC"}],
            data,
            now_ms=NOW,
        )
        self.assertEqual(result["candidates"][0]["market_cap_mapping_status"], "ambiguous")
        self.assertFalse(result["candidates"][0]["market_cap_scoring_eligible"])

    def test_explicit_project_aliases_resolve_exact_coingecko_ids(self):
        candidates = [
            {"symbol": "HOMEUSDT", "base_asset": "HOME"},
            {"symbol": "BANKUSDT", "base_asset": "BANK"},
            {"symbol": "CLOUSDT", "base_asset": "CLO"},
            {"symbol": "SKYAIUSDT", "base_asset": "SKYAI"},
            {"symbol": "TRUSTUSDT", "base_asset": "TRUST"},
            {"symbol": "1000PEPEUSDT", "base_asset": "1000PEPE"},
            {"symbol": "RIVERUSDT", "base_asset": "RIVER"},
        ]
        result = filter_v3_candidates_by_market_cap(candidates, snapshot(), now_ms=NOW)
        self.assertEqual(result["status"], "success")
        mapped = {item["symbol"]: item for item in result["candidates"]}
        expected = {
            "HOMEUSDT": ("home", 1),
            "BANKUSDT": ("lorenzo-protocol", 1),
            "CLOUSDT": ("yei-finance", 1),
            "SKYAIUSDT": ("skyai", 1),
            "TRUSTUSDT": ("intuition", 1),
            "1000PEPEUSDT": ("pepe", 1000),
            "RIVERUSDT": ("river", 1),
        }
        for symbol, (coin_id, multiplier) in expected.items():
            self.assertEqual(mapped[symbol]["market_cap_id"], coin_id)
            self.assertEqual(mapped[symbol]["market_cap_mapping_method"], "explicit_coingecko_id_alias")
            self.assertEqual(mapped[symbol]["market_cap_unit_multiplier"], multiplier)
            self.assertTrue(mapped[symbol]["market_cap_scoring_eligible"])
        self.assertTrue(result["all_market_cap_mappings_verified"])

    def test_explicit_aliases_outside_top250_remain_verified_with_unknown_rank(self):
        data = snapshot()
        alias_ids = {"home", "lorenzo-protocol", "yei-finance", "skyai", "intuition", "pepe"}
        data["coins"] = [item for item in data["coins"] if item["id"] not in alias_ids]
        candidates = [
            {"symbol": "HOMEUSDT", "base_asset": "HOME"},
            {"symbol": "BANKUSDT", "base_asset": "BANK"},
            {"symbol": "CLOUSDT", "base_asset": "CLO"},
            {"symbol": "SKYAIUSDT", "base_asset": "SKYAI"},
            {"symbol": "TRUSTUSDT", "base_asset": "TRUST"},
        ]
        result = filter_v3_candidates_by_market_cap(candidates, data, now_ms=NOW)
        self.assertEqual(result["status"], "success")
        self.assertTrue(result["all_market_cap_mappings_verified"])
        mapped = {item["symbol"]: item for item in result["candidates"]}
        expected_ids = {
            "HOMEUSDT": "home",
            "BANKUSDT": "lorenzo-protocol",
            "CLOUSDT": "yei-finance",
            "SKYAIUSDT": "skyai",
            "TRUSTUSDT": "intuition",
        }
        for symbol, coin_id in expected_ids.items():
            self.assertEqual(mapped[symbol]["market_cap_mapping_status"], "verified")
            self.assertEqual(mapped[symbol]["market_cap_id"], coin_id)
            self.assertIsNone(mapped[symbol]["market_cap_rank"])
            self.assertTrue(mapped[symbol]["market_cap_scoring_eligible"])

    def test_alias_outside_top250_carries_snapshot_top10_exclusion_proof(self):
        data = snapshot()
        alias_ids = {"home", "lorenzo-protocol", "skyai", "intuition"}
        data["coins"] = [item for item in data["coins"] if item["id"] not in alias_ids]
        result = filter_v3_candidates_by_market_cap(
            [{"symbol": "HOMEUSDT", "base_asset": "HOME"}], data, now_ms=NOW
        )
        item = result["candidates"][0]
        self.assertIsNone(item["market_cap_rank"])
        self.assertEqual(item["market_cap_snapshot_as_of_ms"], NOW)
        self.assertTrue(item["market_cap_top10_exclusion_verified"])

    def test_explicit_alias_in_global_top10_is_excluded_by_verified_id(self):
        data = snapshot()
        home_alias = next(item for item in data["coins"] if item["id"] == "home")
        top10_rank_10 = next(item for item in data["coins"] if item["market_cap_rank"] == 10)
        home_alias["market_cap_rank"], top10_rank_10["market_cap_rank"] = (
            top10_rank_10["market_cap_rank"],
            home_alias["market_cap_rank"],
        )
        result = filter_v3_candidates_by_market_cap(
            [{"symbol": "HOMEUSDT", "base_asset": "HOME"}], data, now_ms=NOW
        )
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["excluded"][0]["coingecko_id"], "home")
        self.assertEqual(result["excluded"][0]["reason"], "global_market_cap_top_10")

    def test_explicit_alias_requires_expected_coingecko_symbol(self):
        data = snapshot()
        for item in data["coins"]:
            if item["id"] == "lorenzo-protocol":
                item["symbol"] = "WRONG"
        result = filter_v3_candidates_by_market_cap(
            [{"symbol": "BANKUSDT", "base_asset": "BANK"}], data, now_ms=NOW
        )
        self.assertEqual(result["candidates"][0]["market_cap_mapping_status"], "unmapped")
        self.assertFalse(result["candidates"][0]["market_cap_scoring_eligible"])

    def test_invalid_candidate_base_asset_fails_closed(self):
        result = filter_v3_candidates_by_market_cap(
            [{"symbol": "ABCUSDT", "base_asset": "XYZ"}],
            snapshot(),
            now_ms=NOW,
        )
        self.assertEqual(result["status"], "invalid_data")
        self.assertEqual(result["candidates"], [])

    def test_missing_api_key_does_not_make_network_request(self):
        called = []
        provider = CoinGeckoMarketCapProvider(
            api_key="",
            cache_path=None,
            opener=lambda *args, **kwargs: called.append(args),
            clock_ms=lambda: NOW,
        )
        result = provider.fetch_snapshot()
        self.assertEqual(result["status"], "error")
        self.assertIn("COINGECKO_DEMO_API_KEY", result["reason"])
        self.assertEqual(called, [])

    def test_fetch_uses_demo_key_and_reuses_daily_cache(self):
        calls = []
        with tempfile.TemporaryDirectory() as directory:
            cache_path = os.path.join(directory, "cg.json")

            def opener(request, timeout):
                calls.append((request.get_header("X-cg-demo-api-key"), timeout))
                return FakeResponse(market_payload())

            provider = CoinGeckoMarketCapProvider(
                api_key="test-demo-key",
                cache_path=cache_path,
                opener=opener,
                clock_ms=lambda: NOW,
            )
            first = provider.fetch_snapshot()
            second = provider.fetch_snapshot()
            self.assertEqual(first["status"], "success")
            self.assertEqual(second["status"], "success")
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "test-demo-key")
            self.assertTrue(os.path.exists(cache_path))

            # A new process instance can reuse the persisted daily snapshot.
            offline_provider = CoinGeckoMarketCapProvider(
                api_key="test-demo-key",
                cache_path=cache_path,
                opener=lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("network should not be called")),
                clock_ms=lambda: NOW,
            )
            cached = offline_provider.fetch_snapshot()
            self.assertEqual(cached["status"], "success")


if __name__ == "__main__":
    unittest.main()
