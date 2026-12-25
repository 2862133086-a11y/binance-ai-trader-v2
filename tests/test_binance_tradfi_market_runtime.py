import json
from urllib.parse import parse_qs, urlparse

import pytest

from backend.market_data.binance_tradfi_market_runtime import (
    TradFiMarketDataError,
    collect_many_symbol_snapshots,
    collect_symbol_snapshot,
)


NOW = 1_800_000_000_000


def _payload(path, symbol):
    if path.endswith("/premiumIndex"):
        return {"symbol": symbol, "markPrice": "100.1", "indexPrice": "100",
                "lastFundingRate": "-0.0001", "nextFundingTime": NOW + 1000, "time": NOW}
    if path.endswith("/bookTicker"):
        return {"symbol": symbol, "bidPrice": "100", "bidQty": "2",
                "askPrice": "100.2", "askQty": "3"}
    if path.endswith("/depth"):
        return {"lastUpdateId": 123, "bids": [["100", "2"]], "asks": [["100.2", "3"]]}
    if path.endswith("/aggTrades"):
        return [{"a": 1, "p": "100.1", "q": "0.2", "f": 1, "l": 1, "T": NOW, "m": False, "M": True}]
    if path.endswith("/fundingRate"):
        return [{"symbol": symbol, "fundingTime": NOW - 1000, "fundingRate": "-0.0001"}]
    if path.endswith("/klines"):
        return [[NOW - 60000, "99", "101", "98", "100", "10", NOW, "1000", 10, "5", "500", "0"],
                [NOW, "100", "102", "99", "101", "11", NOW + 60000, "1100", 11, "6", "600", "0"]]
    raise AssertionError(path)


def _opener_factory(*, mutate=None):
    def opener(url, timeout):
        parsed = urlparse(url)
        symbol = parse_qs(parsed.query)["symbol"][0]
        payload = _payload(parsed.path, symbol)
        if mutate:
            payload = mutate(parsed.path, payload)
        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
            def read(self):
                return json.dumps(payload).encode()
        return Response()
    return opener


def test_collects_valid_snapshot_for_any_symbol_without_hardcoded_ticker_list():
    result = collect_symbol_snapshot(
        "METAUSDT", opener=_opener_factory(), clock_ms=lambda: NOW,
    )
    assert result["symbol"] == "METAUSDT"
    assert result["mark_price"] == "100.1"
    assert result["index_price"] == "100"
    assert result["best_bid"] == "100"
    assert result["best_ask"] == "100.2"
    assert result["depth_last_update_id"] == 123
    assert result["funding_history_latest_rate"] == "-0.0001"
    assert result["automatic_trading_allowed"] is False
    assert result["paper_only"] is True


def test_rejects_stale_mark_price():
    def mutate(path, payload):
        if path.endswith("/premiumIndex"):
            payload["time"] = NOW - 20_000
        return payload
    with pytest.raises(TradFiMarketDataError, match="stale"):
        collect_symbol_snapshot("GOOGLUSDT", opener=_opener_factory(mutate=mutate),
                                clock_ms=lambda: NOW)


def test_rejects_symbol_mismatch():
    def mutate(path, payload):
        if path.endswith("/premiumIndex"):
            payload["symbol"] = "NVDAUSDT"
        return payload
    with pytest.raises(TradFiMarketDataError, match="symbol mismatch"):
        collect_symbol_snapshot("METAUSDT", opener=_opener_factory(mutate=mutate),
                                clock_ms=lambda: NOW)


def test_rejects_crossed_order_book():
    def mutate(path, payload):
        if path.endswith("/bookTicker"):
            payload["askPrice"] = "99"
        return payload
    with pytest.raises(TradFiMarketDataError, match="crossed"):
        collect_symbol_snapshot("AMZNUSDT", opener=_opener_factory(mutate=mutate),
                                clock_ms=lambda: NOW)


def test_collect_many_continues_after_one_symbol_failure():
    def opener(url, timeout):
        if "symbol=BADUSDT" in url:
            raise OSError("offline")
        return _opener_factory()(url, timeout)
    result = collect_many_symbol_snapshots(
        ["NVDAUSDT", "BADUSDT", "METAUSDT"], opener=opener, clock_ms=lambda: NOW,
    )
    assert result["requested_symbols"] == ["NVDAUSDT", "BADUSDT", "METAUSDT"]
    assert result["success_count"] == 2
    assert result["error_count"] == 1
    assert [row["symbol"] for row in result["snapshots"]] == ["NVDAUSDT", "METAUSDT"]
    assert result["errors"][0]["symbol"] == "BADUSDT"
    assert result["automatic_trading_allowed"] is False


def test_rejects_duplicate_and_noncanonical_symbol_lists():
    with pytest.raises(ValueError, match="duplicates"):
        collect_many_symbol_snapshots(["NVDAUSDT", "NVDAUSDT"])
    with pytest.raises(ValueError, match="uppercase"):
        collect_many_symbol_snapshots(["nvdausdt"])
