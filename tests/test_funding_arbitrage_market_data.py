import time
from urllib.error import URLError

import pytest

from backend.market_data import funding_arbitrage_market_data as market


def responses(*, interval_info=None, next_offset_ms=60_000, premium_time_offset_ms=0):
    now = int(time.time() * 1000)
    return [
        {"symbol": "BTCUSDT", "price": "100000.0"},
        {
            "symbol": "BTCUSDT",
            "markPrice": "100010.0",
            "indexPrice": "100005.0",
            "lastFundingRate": "0.0001",
            "nextFundingTime": now + next_offset_ms,
            "time": now + premium_time_offset_ms,
        },
        [] if interval_info is None else interval_info,
    ]


def patch_responses(monkeypatch, payloads):
    iterator = iter(payloads)
    monkeypatch.setattr(market, "_get_json", lambda url: next(iterator))


def test_snapshot_keeps_historical_funding_separate_from_prediction(monkeypatch):
    patch_responses(monkeypatch, responses())
    result = market.get_funding_arbitrage_market_snapshot("btcusdt")

    assert result["status"] == "success"
    assert result["symbol"] == "BTCUSDT"
    assert result["observed_last_funding_rate"] == 0.0001
    assert result["predicted_funding_rate"] is None
    assert result["forecast_required"] is True
    assert result["funding_interval_hours"] == 8
    assert result["funding_interval_source"] == "binance_default_8h"


def test_snapshot_uses_exchange_adjusted_funding_interval(monkeypatch):
    patch_responses(monkeypatch, responses(
        interval_info=[{"symbol": "BTCUSDT", "fundingIntervalHours": 4}]
    ))
    result = market.get_funding_arbitrage_market_snapshot("BTCUSDT")

    assert result["status"] == "success"
    assert result["funding_interval_hours"] == 4
    assert result["funding_interval_source"] == "binance_funding_info"


def test_snapshot_rejects_stale_perpetual_market_timestamp(monkeypatch):
    patch_responses(monkeypatch, responses(premium_time_offset_ms=-31_000))
    result = market.get_funding_arbitrage_market_snapshot("BTCUSDT")

    assert result["status"] == "error"
    assert "过期" in result["message"]


def test_snapshot_rejects_future_perpetual_market_timestamp(monkeypatch):
    patch_responses(monkeypatch, responses(premium_time_offset_ms=61_000))
    result = market.get_funding_arbitrage_market_snapshot("BTCUSDT")

    assert result["status"] == "error"
    assert "未来" in result["message"]


def test_snapshot_rejects_invalid_adjusted_interval(monkeypatch):
    patch_responses(monkeypatch, responses(
        interval_info=[{"symbol": "BTCUSDT", "fundingIntervalHours": 0}]
    ))
    result = market.get_funding_arbitrage_market_snapshot("BTCUSDT")

    assert result["status"] == "error"
    assert "间隔无效" in result["message"]


def test_snapshot_rejects_expired_next_funding_time(monkeypatch):
    patch_responses(monkeypatch, responses(next_offset_ms=-1))
    result = market.get_funding_arbitrage_market_snapshot("BTCUSDT")

    assert result["status"] == "error"
    assert "已过" in result["message"]


def test_snapshot_rejects_mismatched_symbol(monkeypatch):
    payloads = responses()
    payloads[0]["symbol"] = "ETHUSDT"
    patch_responses(monkeypatch, payloads)
    result = market.get_funding_arbitrage_market_snapshot("BTCUSDT")

    assert result["status"] == "error"
    assert "不匹配" in result["message"]


def test_snapshot_reports_public_api_network_failure(monkeypatch):
    def fail(_url):
        raise URLError("offline")

    monkeypatch.setattr(market, "_get_json", fail)
    result = market.get_funding_arbitrage_market_snapshot("BTCUSDT")

    assert result["status"] == "error"
    assert "网络错误" in result["message"]


@pytest.mark.parametrize("symbol", ["", "BTC/USDT", "A" * 31, None])
def test_snapshot_rejects_invalid_symbol_without_network(monkeypatch, symbol):
    def unexpected(_url):
        raise AssertionError("network must not be called")

    monkeypatch.setattr(market, "_get_json", unexpected)
    result = market.get_funding_arbitrage_market_snapshot(symbol)

    assert result["status"] == "error"

@pytest.mark.parametrize(
    "market_type,expected_url",
    [
        ("spot", "https://api.binance.com/api/v3/depth"),
        ("perpetual", "https://fapi.binance.com/fapi/v1/depth"),
    ],
)
def test_order_book_fetch_uses_correct_public_market_endpoint(monkeypatch, market_type, expected_url):
    payload = {
        "lastUpdateId": 123,
        "bids": [["99.9", "2"], ["99.8", "3"]],
        "asks": [["100.1", "4"], ["100.2", "5"]],
    }
    seen = {}

    def fake_get(url):
        seen["url"] = url
        return payload

    monkeypatch.setattr(market, "_get_json", fake_get)
    monkeypatch.setattr(market.time, "time", lambda: 123.456)
    result = market.get_funding_arbitrage_order_book(
        "btcusdt", market_type=market_type, limit=20
    )

    assert result["status"] == "success"
    assert result["symbol"] == "BTCUSDT"
    assert result["last_update_id"] == 123
    assert result["timestamp_ms"] == 123456
    assert result["timestamp_semantics"] == "local_receive_time_not_exchange_event_time"
    assert seen["url"].startswith(expected_url)


def test_order_book_fetch_rejects_invalid_payload(monkeypatch):
    monkeypatch.setattr(
        market,
        "_get_json",
        lambda _url: {
            "lastUpdateId": 1,
            "bids": [["100", "1"], ["100", "2"]],
            "asks": [["101", "1"]],
        },
    )
    result = market.get_funding_arbitrage_order_book(
        "BTCUSDT", market_type="spot"
    )

    assert result["status"] == "error"
    assert "排序无效" in result["message"]


@pytest.mark.parametrize(
    "symbol,market_type,limit",
    [
        ("", "spot", 100),
        ("BTC/USDT", "spot", 100),
        ("BTCUSDT", "margin", 100),
        ("BTCUSDT", "spot", True),
        ("BTCUSDT", "spot", 101),
    ],
)
def test_order_book_fetch_rejects_invalid_arguments_without_network(
    monkeypatch, symbol, market_type, limit
):
    def unexpected(_url):
        raise AssertionError("network must not be called")

    monkeypatch.setattr(market, "_get_json", unexpected)
    result = market.get_funding_arbitrage_order_book(
        symbol, market_type=market_type, limit=limit
    )

    assert result["status"] == "error"

def test_parallel_order_book_fetch_returns_pair_with_bounded_receive_skew(monkeypatch):
    def fake_fetch(symbol, *, market_type, limit):
        return {
            "status": "success",
            "symbol": symbol,
            "market_type": market_type,
            "timestamp_ms": 10_000 if market_type == "spot" else 10_250,
            "bids": [["99", "1"]],
            "asks": [["101", "1"]],
        }

    monkeypatch.setattr(market, "get_funding_arbitrage_order_book", fake_fetch)
    result = market.get_funding_arbitrage_order_books(
        "BTCUSDT", max_receive_skew_ms=300
    )

    assert result["status"] == "success"
    assert result["receive_skew_ms"] == 250
    assert result["spot"]["market_type"] == "spot"
    assert result["perpetual"]["market_type"] == "perpetual"


def test_parallel_order_book_fetch_rejects_excessive_receive_skew(monkeypatch):
    def fake_fetch(symbol, *, market_type, limit):
        return {
            "status": "success",
            "symbol": symbol,
            "market_type": market_type,
            "timestamp_ms": 10_000 if market_type == "spot" else 12_000,
            "bids": [["99", "1"]],
            "asks": [["101", "1"]],
        }

    monkeypatch.setattr(market, "get_funding_arbitrage_order_book", fake_fetch)
    result = market.get_funding_arbitrage_order_books(
        "BTCUSDT", max_receive_skew_ms=500
    )

    assert result["status"] == "error"
    assert "偏差超过上限" in result["message"]


def test_parallel_order_book_fetch_rejects_one_failed_leg(monkeypatch):
    def fake_fetch(symbol, *, market_type, limit):
        if market_type == "spot":
            return {"status": "error", "symbol": symbol, "message": "offline"}
        return {
            "status": "success",
            "symbol": symbol,
            "market_type": market_type,
            "timestamp_ms": 10_000,
            "bids": [["99", "1"]],
            "asks": [["101", "1"]],
        }

    monkeypatch.setattr(market, "get_funding_arbitrage_order_book", fake_fetch)
    result = market.get_funding_arbitrage_order_books("BTCUSDT")

    assert result["status"] == "error"
    assert "不完整双腿快照" in result["message"]


def test_parallel_order_book_fetch_rejects_invalid_skew_limit():
    result = market.get_funding_arbitrage_order_books(
        "BTCUSDT", max_receive_skew_ms=True
    )
    assert result["status"] == "error"



def test_snapshot_rejects_cross_source_timestamp_skew_over_ten_seconds(monkeypatch):
    patch_responses(monkeypatch, responses(premium_time_offset_ms=-11_000))
    result = market.get_funding_arbitrage_market_snapshot("BTCUSDT")
    assert result["status"] == "error"
    assert "跨来源时间差超限" in result["message"]


def test_snapshot_exposes_source_observation_timestamps(monkeypatch):
    patch_responses(monkeypatch, responses())
    result = market.get_funding_arbitrage_market_snapshot("BTCUSDT")
    assert result["status"] == "success"
    assert result["spot_observed_at_ms"] > 0
    assert result["perpetual_observed_at_ms"] > 0
    assert result["source_timestamp_skew_ms"] <= 10_000
    assert isinstance(result["basis_alerts"], list)


def test_risk_market_snapshot_uses_only_spot_and_perpetual_price_endpoints(monkeypatch):
    payloads = responses()
    calls = []
    iterator = iter(payloads)
    monkeypatch.setattr(
        market,
        "_get_json",
        lambda url: (calls.append(url), next(iterator))[1],
    )

    result = market.get_funding_arbitrage_risk_market_snapshot("btcusdt")

    assert result["status"] == "success"
    assert result["symbol"] == "BTCUSDT"
    assert result["spot_price"] == 100_000.0
    assert result["perpetual_mark_price"] == 100_010.0
    assert len(calls) == 2
    assert all("fundingInfo" not in url for url in calls)


def test_risk_market_snapshot_rejects_stale_perpetual_price(monkeypatch):
    patch_responses(monkeypatch, responses(premium_time_offset_ms=-31_000))

    result = market.get_funding_arbitrage_risk_market_snapshot("BTCUSDT")

    assert result["status"] == "error"
    assert "过期" in result["message"]


def test_risk_market_snapshot_rejects_mismatched_symbol(monkeypatch):
    payloads = responses()
    payloads[0]["symbol"] = "ETHUSDT"
    patch_responses(monkeypatch, payloads)

    result = market.get_funding_arbitrage_risk_market_snapshot("BTCUSDT")

    assert result["status"] == "error"
    assert "交易对不匹配" in result["message"]


def test_risk_market_snapshot_reports_public_network_failure(monkeypatch):
    def fail(_url):
        raise URLError("offline")

    monkeypatch.setattr(market, "_get_json", fail)

    result = market.get_funding_arbitrage_risk_market_snapshot("BTCUSDT")

    assert result["status"] == "error"
    assert "网络错误" in result["message"]
