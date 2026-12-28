import json
import sys
import time

import pytest

from backend.market_data.kline_provider import BinanceKlineProvider
from backend.strategy.altcoin_scanner import (
    AltcoinAnomalyScanner,
    main,
)


def make_pump_klines():
    candles = []
    for _ in range(21):
        candles.append({
            "open": 100,
            "high": 101,
            "low": 99,
            "close": 100,
            "volume": 100,
        })

    previous_close = 100
    for index in range(11):
        close = 102 + index * 2
        candles.append({
            "open": previous_close,
            "high": close + 1,
            "low": previous_close - 1,
            "close": close,
            "volume": 500,
        })
        previous_close = close

    candles.append({
        "open": 122,
        "high": 130,
        "low": 121,
        "close": 129,
        "volume": 500,
    })
    return candles


def make_early_watch_klines():
    candles = [
        {
            "open": 100,
            "high": 101,
            "low": 99,
            "close": 100,
            "volume": 100,
        }
        for _ in range(21)
    ]
    previous_close = 100
    for close in range(101, 112):
        candles.append({
            "open": previous_close,
            "high": close + 1,
            "low": previous_close - 1,
            "close": close,
            "volume": 250,
        })
        previous_close = close

    candles.append({
        "open": 111,
        "high": 112,
        "low": 109,
        "close": 110,
        "volume": 250,
    })
    return candles


def make_scanner(monkeypatch=None, results=None):
    provider = BinanceKlineProvider()
    results = results or {}

    def fake_fetch(symbol, **kwargs):
        if symbol in results:
            return results[symbol]
        return {
            "status": "success",
            "symbol": symbol,
            "data": make_pump_klines(),
        }

    provider.fetch_and_cache = fake_fetch
    return AltcoinAnomalyScanner(
        kline_provider=provider,
        ticker_source=lambda: {
            "status": "success",
            "data": [
                {
                    "symbol": "DOGEUSDT",
                    "quote_volume": 10_000_000,
                    "price_change_percent": 10,
                    "last_price": 0.2,
                },
                {
                    "symbol": "BADUSDT",
                    "quote_volume": 9_000_000,
                    "price_change_percent": 5,
                    "last_price": 0.1,
                },
            ],
        },
        leverage_context_source=lambda symbol, **kwargs: {
            "status": "success",
            "symbol": symbol,
            "open_interest_change_percent": 1.0,
            "funding_rate": 0.0001,
            "leverage_signal": "neutral",
        },
    )



def test_scan_symbol_fetches_full_utc_day_15m_window_for_quote_volume_and_v2(monkeypatch):
    now = int(time.time() * 1000)
    # Keep the scorer's UTC-day boundary fixed to the fixture's reference time.
    monkeypatch.setattr(
        "backend.strategy.altcoin_anomaly_score_v2.time.time",
        lambda: now / 1000,
    )
    day_ms = 86400000
    candle_ms = 900000
    first_day = (now // day_ms) * day_ms - 4 * day_ms
    calls = []
    rows_15m = []
    for index in range(384):
        open_time = first_day + index * candle_ms
        rows_15m.append({
            "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
            "volume": 100.0, "quote_volume": 1000.0,
            "taker_buy_base_volume": 60.0,
            "open_time": open_time, "close_time": open_time + candle_ms - 1,
        })
    last_closed_5m = (now // 300000) * 300000 - 1
    rows_5m = []
    for index in range(877):
        close_time = last_closed_5m - (876 - index) * 300000
        close = 100.0 + index * 0.01
        rows_5m.append({
            "open": close - 0.1, "high": close + 1.0, "low": close - 1.0, "close": close,
            "volume": 100.0, "quote_volume": 10000.0,
            "taker_buy_base_volume": 60.0,
            "open_time": close_time - 299999, "close_time": close_time,
        })
    provider = BinanceKlineProvider()
    def fake_fetch(symbol, **kwargs):
        calls.append(dict(kwargs))
        rows = rows_15m if kwargs["interval"] == "15m" else rows_5m
        return {"status": "success", "symbol": symbol, "data": rows}

    provider.fetch_and_cache = fake_fetch
    scanner = AltcoinAnomalyScanner(kline_provider=provider)
    result = scanner.scan_symbol("DOGEUSDT", interval="5m", limit=100)

    assert result["status"] == "success"
    assert any(call["interval"] == "5m" and call["limit"] == 877 for call in calls)
    assert any(call["interval"] == "15m" and call["limit"] == 481 for call in calls)
    assert result["research_price_metrics"]["status"] == "success"
    assert result["three_day_quote_volume"]["status"] == "success", result["three_day_quote_volume"]
    assert result["three_day_quote_volume"]["candle_interval"] == "15m"
    assert result["short_executable"] is False


def test_scan_symbol_returns_research_alert_without_trade_permission(monkeypatch):
    scanner = make_scanner(monkeypatch)

    result = scanner.scan_symbol("dogeusdt", rolling_volume_change_ratio=3.0)

    assert result["status"] == "success"
    assert result["symbol"] == "DOGEUSDT"
    assert result["alert"] is False
    assert result["anomaly_score"] is None
    assert result["legacy_anomaly_score"] > 0
    assert result["stage"] == "pump_detected"
    assert result["short_executable"] is False
    assert "executed" not in result


def test_scan_symbols_deduplicates_and_sorts_alerts(monkeypatch):
    scanner = make_scanner(monkeypatch)

    result = scanner.scan_symbols(
        ["DOGEUSDT", "XRPUSDT", "dogeusdt"],
        rolling_volume_change_ratios={"DOGEUSDT": 3.0, "XRPUSDT": 3.0},
    )

    assert result["status"] == "success"
    assert result["scanned"] == 2
    assert result["alerts"] == []
    assert all(item["alert"] is False for item in result["results"])
    assert all(item["anomaly_score"] is None for item in result["results"])
    assert all(
        item["short_executable"] is False
        for item in result["results"]
    )


def test_scan_symbol_fails_closed_on_provider_error(monkeypatch):
    provider = BinanceKlineProvider()

    def broken_fetch(**kwargs):
        raise RuntimeError("public endpoint failed")

    monkeypatch.setattr(provider, "fetch_and_cache", broken_fetch)
    scanner = AltcoinAnomalyScanner(kline_provider=provider)

    result = scanner.scan_symbol("BTCUSDT")

    assert result["status"] == "error"
    assert result["alert"] is False
    assert result["short_executable"] is False


def test_scan_symbols_reports_partial_failures(monkeypatch):
    scanner = make_scanner(
        monkeypatch,
        results={
            "BADUSDT": {
                "status": "error",
                "message": "symbol unavailable",
                "data": [],
            },
        },
    )

    result = scanner.scan_symbols(
        ["DOGEUSDT", "BADUSDT"],
        rolling_volume_change_ratios={"DOGEUSDT": 3.0},
    )

    assert result["status"] == "partial"
    assert result["scanned"] == 2
    assert result["error_count"] == 1
    assert result["alerts"] == []


def test_scan_symbols_rejects_more_than_maximum(monkeypatch):
    scanner = make_scanner(monkeypatch)

    result = scanner.scan_symbols([
        f"COIN{index}USDT"
        for index in range(51)
    ])

    assert result["status"] == "error"
    assert result["scanned"] == 0


def test_scan_symbols_rejects_invalid_symbol_before_fetch(monkeypatch):
    calls = []
    provider = BinanceKlineProvider()
    monkeypatch.setattr(
        provider,
        "fetch_and_cache",
        lambda **kwargs: calls.append(kwargs),
    )
    scanner = AltcoinAnomalyScanner(kline_provider=provider)

    result = scanner.scan_symbols(["DOGEUSDT", "BAD-USDT"])

    assert result["status"] == "error"
    assert calls == []


@pytest.mark.parametrize(
    "threshold",
    [True, -1, 101, float("nan"), float("inf")],
)
def test_scanner_rejects_invalid_alert_threshold(threshold):
    with pytest.raises(ValueError):
        AltcoinAnomalyScanner(
            alert_score_threshold=threshold
        )



def test_legacy_early_watch_stage_does_not_create_v22_alert():
    provider = BinanceKlineProvider()
    monkeypatch_results = {
        "EARLYUSDT": {
            "status": "success",
            "symbol": "EARLYUSDT",
            "data": make_early_watch_klines(),
        },
    }

    def fake_fetch(symbol, **kwargs):
        return monkeypatch_results[symbol]

    provider.fetch_and_cache = fake_fetch
    scanner = AltcoinAnomalyScanner(kline_provider=provider)

    result = scanner.scan_symbol("EARLYUSDT")

    assert result["status"] == "success"
    assert result["stage"] == "early_watch"
    assert result["alert"] is False
    assert result["anomaly_score"] is None
    assert result["legacy_anomaly_score"] is not None
    assert result["pump_detected"] is False
    assert result["short_executable"] is False



def test_scan_market_filters_and_prioritizes_liquid_altcoins():
    provider = BinanceKlineProvider()
    calls = []

    def fake_fetch(symbol, **kwargs):
        calls.append((symbol, kwargs.get("interval")))
        return {
            "status": "success",
            "symbol": symbol,
            "data": make_pump_klines(),
        }

    provider.fetch_and_cache = fake_fetch
    tickers = {
        "status": "success",
        "data": [
            {
                "symbol": "BTCUSDT",
                "quote_volume": 1_000_000_000,
                "price_change_percent": 2,
                "last_price": 95000,
            },
            {
                "symbol": "ETHUSDT",
                "quote_volume": 500_000_000,
                "price_change_percent": 3,
                "last_price": 3000,
            },
            {
                "symbol": "DOGEUSDT",
                "quote_volume": 30_000_000,
                "price_change_percent": 15,
                "last_price": 0.2,
            },
            {
                "symbol": "ADAUSDT",
                "quote_volume": 20_000_000,
                "price_change_percent": 8,
                "last_price": 0.5,
            },
            {
                "symbol": "XRPUSDT",
                "quote_volume": 10_000_000,
                "price_change_percent": 4,
                "last_price": 2,
            },
            {
                "symbol": "USDCUSDT",
                "quote_volume": 100_000_000,
                "price_change_percent": 0,
                "last_price": 1,
            },
        ],
    }
    scanner = AltcoinAnomalyScanner(
        kline_provider=provider,
        ticker_source=lambda: tickers,
        leverage_context_source=lambda symbol, **kwargs: {
            "status": "success",
            "symbol": symbol,
            "open_interest_change_percent": 1.0,
            "funding_rate": 0.0001,
            "leverage_signal": "neutral",
        },
    )

    scanner._rolling_volume_change_ratio = lambda symbol: 3.0
    result = scanner.scan_market(
        max_symbols=2,
        min_quote_volume=5_000_000,
    )

    assert result["status"] == "success"
    assert result["candidate_count"] == 3
    assert result["scanned"] == 2
    assert result["selected_symbols"] == ["DOGEUSDT", "ADAUSDT"]
    assert [symbol for symbol, interval in calls if interval == "5m"] == ["DOGEUSDT", "ADAUSDT"]
    assert all(
        item["short_executable"] is False
        for item in result["results"]
    )


def test_scan_market_skips_unused_oi_and_funding_without_research_store():
    scanner = make_scanner(monkeypatch=None)
    scanner._rolling_volume_change_ratio = lambda symbol: 3.0
    result = scanner.scan_market(
        min_quote_volume=0,
        max_symbols=1,
    )

    assert result["status"] == "success"
    assert result["leverage_context_error_count"] == 0
    context = result["results"][0]["leverage_context"]
    assert context["status"] == "not_requested"
    assert result["results"][0]["alert"] is False


def test_scan_market_reports_partial_when_leverage_context_is_unavailable():
    provider = BinanceKlineProvider()
    provider.fetch_and_cache = lambda symbol, **kwargs: {
        "status": "success",
        "symbol": symbol,
        "data": make_pump_klines(),
    }
    scanner = AltcoinAnomalyScanner(
        kline_provider=provider,
        ticker_source=lambda: {
            "status": "success",
            "data": [{
                "symbol": "DOGEUSDT",
                "quote_volume": 10_000_000,
                "price_change_percent": 10,
                "last_price": 0.2,
            }],
        },
        leverage_context_source=lambda symbol, **kwargs: {
            "status": "error",
            "message": "funding endpoint unavailable",
        },
    )

    class FakeOrderBookStore:
        def record(self, payload):
            return {
                "status": "baseline_pending",
                "symbol": payload["symbol"],
                "metrics": None,
            }

    scanner.order_book_history_store = FakeOrderBookStore()
    scanner.order_book_source = lambda symbol, limit: {
        "status": "success",
        "symbol": symbol,
        "timestamp": int(time.time() * 1000),
        "bids": [["0.199", "100"]],
        "asks": [["0.201", "100"]],
    }
    scanner._rolling_volume_change_ratio = lambda symbol: 3.0
    result = scanner.scan_market(min_quote_volume=0, max_symbols=1)

    assert result["status"] == "partial"
    assert result["leverage_context_error_count"] == 1
    assert result["results"][0]["alert"] is False
    assert result["results"][0]["anomaly_v2"]["status"] == "incomplete"
    assert result["results"][0]["leverage_context"]["status"] == "error"


def test_scan_market_fails_closed_when_market_statistics_fail():
    scanner = AltcoinAnomalyScanner(
        ticker_source=lambda: {
            "status": "error",
            "message": "ticker statistics unavailable",
            "data": [],
        },
    )

    result = scanner.scan_market()

    assert result["status"] == "error"
    assert result["scanned"] == 0
    assert "ticker statistics unavailable" in result["reason"]


def test_scan_market_rejects_invalid_market_statistics():
    provider = BinanceKlineProvider()
    scanner = AltcoinAnomalyScanner(
        kline_provider=provider,
        ticker_source=lambda: {
            "status": "success",
            "data": [{
                "symbol": "DOGEUSDT",
                "quote_volume": True,
                "price_change_percent": 10,
                "last_price": 0.2,
            }],
        },
    )

    result = scanner.scan_market()

    assert result["status"] == "error"
    assert result["scanned"] == 0


def test_scan_market_returns_empty_success_when_no_liquid_alts():
    scanner = AltcoinAnomalyScanner(
        ticker_source=lambda: {
            "status": "success",
            "data": [{
                "symbol": "BTCUSDT",
                "quote_volume": 1_000_000_000,
                "price_change_percent": 2,
                "last_price": 95000,
            }],
        },
    )

    result = scanner.scan_market()

    assert result["status"] == "success"
    assert result["scanned"] == 0
    assert result["alerts"] == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_symbols": True},
        {"max_symbols": 0},
        {"max_symbols": 51},
        {"min_quote_volume": float("nan")},
        {"min_quote_volume": -1},
        {"min_quote_volume": True},
    ],
)
def test_scan_market_rejects_invalid_scan_limits(kwargs):
    scanner = AltcoinAnomalyScanner(
        ticker_source=lambda: {
            "status": "success",
            "data": [],
        },
    )

    result = scanner.scan_market(**kwargs)

    assert result["status"] == "error"
    assert result["scanned"] == 0



def test_scanner_cli_prints_json_without_trading(monkeypatch, capsys):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "altcoin_scanner",
            "--max-symbols",
            "5",
            "--min-quote-volume",
            "1000000",
        ],
    )
    monkeypatch.setattr(
        AltcoinAnomalyScanner,
        "scan_market",
        lambda self, **kwargs: {
            "status": "success",
            "scanned": 0,
            "alerts": [],
            "short_executable": False,
        },
    )

    main()

    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "success"
    assert output["short_executable"] is False



def test_scanner_cli_returns_nonzero_for_failed_scan(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["altcoin_scanner"])
    monkeypatch.setattr(
        AltcoinAnomalyScanner,
        "scan_market",
        lambda self, **kwargs: {
            "status": "error",
            "reason": "market data unavailable",
        },
    )

    with pytest.raises(SystemExit) as error:
        main()

    assert error.value.code == 1


def test_scan_market_skips_leverage_requests_for_non_alert_symbols():
    provider = BinanceKlineProvider()
    provider.fetch_and_cache = lambda symbol, **kwargs: {
        "status": "success",
        "symbol": symbol,
        "data": [
            {
                "open": 100,
                "high": 101,
                "low": 99,
                "close": 100,
                "volume": 100,
            }
            for _ in range(40)
        ],
    }

    def unexpected_leverage_request(*args, **kwargs):
        raise AssertionError("普通候选币不应请求杠杆背景数据")

    scanner = AltcoinAnomalyScanner(
        kline_provider=provider,
        ticker_source=lambda: {
            "status": "success",
            "data": [{
                "symbol": "DOGEUSDT",
                "quote_volume": 10_000_000,
                "price_change_percent": 1,
                "last_price": 0.2,
            }],
        },
        leverage_context_source=unexpected_leverage_request,
    )

    result = scanner.scan_market(min_quote_volume=0, max_symbols=1)

    assert result["status"] == "success"
    assert result["leverage_context_error_count"] == 0
    assert result["alerts"] == []
    assert result["results"][0]["leverage_context"]["status"] == "not_requested"


def test_scan_market_filters_nontrading_and_newly_listed_contracts():
    provider = BinanceKlineProvider()
    provider.fetch_and_cache = lambda symbol, **kwargs: {
        "status": "success", "symbol": symbol, "data": make_pump_klines(),
    }
    tickers = {
        "status": "success",
        "data": [
            {"symbol": "DOGEUSDT", "quote_volume": 30_000_000,
             "price_change_percent": 10, "last_price": 0.2},
            {"symbol": "NEWUSDT", "quote_volume": 20_000_000,
             "price_change_percent": 20, "last_price": 0.1},
            {"symbol": "HALTEDUSDT", "quote_volume": 10_000_000,
             "price_change_percent": 5, "last_price": 0.3},
        ],
    }
    contracts = {
        "status": "success",
        "data": [
            {"symbol": "DOGEUSDT", "tradable": True, "listing_age_days": 100,
             "status": "TRADING", "contract_type": "PERPETUAL", "underlying_type": "COIN"},
            {"symbol": "NEWUSDT", "tradable": True, "listing_age_days": 2,
             "status": "TRADING", "contract_type": "PERPETUAL", "underlying_type": "COIN"},
            {"symbol": "HALTEDUSDT", "tradable": False, "listing_age_days": 200,
             "status": "SETTLING", "contract_type": "PERPETUAL", "underlying_type": "COIN"},
        ],
    }
    scanner = AltcoinAnomalyScanner(
        kline_provider=provider,
        ticker_source=lambda: tickers,
        contract_metadata_source=lambda: contracts,
        leverage_context_source=lambda symbol, **kwargs: {
            "status": "success", "symbol": symbol,
            "open_interest_change_percent": 1.0,
            "funding_rate": 0.0001, "leverage_signal": "neutral",
        },
    )
    result = scanner.scan_market(min_quote_volume=0, max_symbols=5)

    assert result["status"] == "success"
    assert result["candidate_count"] == 1
    assert result["selected_symbols"] == ["DOGEUSDT"]
    assert result["results"][0]["market_context"]["listing_age_days"] == 100
    assert result["results"][0]["market_context"]["underlying_type"] == "COIN"


def test_scan_market_excludes_equity_and_commodity_underlyings():
    provider = BinanceKlineProvider()
    calls = []
    provider.fetch_and_cache = lambda symbol, **kwargs: (
        calls.append((symbol, kwargs.get("interval"))) or {
            "status": "success", "symbol": symbol, "data": make_pump_klines(),
        }
    )
    tickers = {
        "status": "success",
        "data": [
            {"symbol": symbol, "quote_volume": 50_000_000,
             "price_change_percent": 5, "last_price": 10}
            for symbol in ("DOGEUSDT", "MSTRUSDT", "SOXLUSDT", "XAUUSDT", "XAGUSDT")
        ],
    }
    contracts = {
        "status": "success",
        "data": [
            {"symbol": "DOGEUSDT", "tradable": True, "listing_age_days": 100,
             "status": "TRADING", "contract_type": "PERPETUAL",
             "underlying_type": "COIN"},
            {"symbol": "MSTRUSDT", "tradable": False, "listing_age_days": 100,
             "status": "TRADING", "contract_type": "TRADIFI_PERPETUAL",
             "underlying_type": "EQUITY"},
            {"symbol": "SOXLUSDT", "tradable": False, "listing_age_days": 100,
             "status": "TRADING", "contract_type": "TRADIFI_PERPETUAL",
             "underlying_type": "EQUITY"},
            {"symbol": "XAUUSDT", "tradable": False, "listing_age_days": 100,
             "status": "TRADING", "contract_type": "TRADIFI_PERPETUAL",
             "underlying_type": "COMMODITY"},
            {"symbol": "XAGUSDT", "tradable": False, "listing_age_days": 100,
             "status": "TRADING", "contract_type": "TRADIFI_PERPETUAL",
             "underlying_type": "COMMODITY"},
        ],
    }
    scanner = AltcoinAnomalyScanner(
        kline_provider=provider,
        ticker_source=lambda: tickers,
        contract_metadata_source=lambda: contracts,
    )
    scanner._rolling_volume_change_ratio = lambda symbol: None
    result = scanner.scan_market(min_quote_volume=0, max_symbols=10)

    assert result["status"] == "success"
    assert result["selected_symbols"] == ["DOGEUSDT"]
    assert [symbol for symbol, interval in calls if interval == "5m"] == ["DOGEUSDT"]


def test_scan_market_fails_closed_when_contract_metadata_is_unavailable():
    scanner = AltcoinAnomalyScanner(
        ticker_source=lambda: {"status": "success", "data": []},
        contract_metadata_source=lambda: {
            "status": "error", "message": "exchangeInfo unavailable",
        },
    )
    result = scanner.scan_market()
    assert result["status"] == "error"
    assert result["scanned"] == 0
    assert "exchangeInfo unavailable" in result["reason"]


def test_scan_market_rejects_invalid_listing_age_threshold():
    scanner = AltcoinAnomalyScanner(
        ticker_source=lambda: {"status": "success", "data": []},
        contract_metadata_source=lambda: {"status": "success", "data": []},
    )
    result = scanner.scan_market(min_listing_age_days=float("nan"))
    assert result["status"] == "error"
    assert result["scanned"] == 0


def test_rolling_volume_change_ratio_compares_latest_24_closed_hours_to_previous_24():
    provider = BinanceKlineProvider()
    candles = [
        {"open": 1, "high": 1, "low": 1, "close": 1, "volume": 10}
        for _ in range(24)
    ] + [
        {"open": 1, "high": 1, "low": 1, "close": 1, "volume": 20}
        for _ in range(24)
    ]
    provider.fetch_and_cache = lambda **kwargs: {
        "status": "success", "symbol": "TESTUSDT", "data": candles,
    }
    scanner = AltcoinAnomalyScanner(kline_provider=provider)

    assert scanner._rolling_volume_change_ratio("TESTUSDT") == 2.0


def test_rolling_volume_change_ratio_fails_closed_without_48_closed_hours():
    provider = BinanceKlineProvider()
    provider.fetch_and_cache = lambda **kwargs: {
        "status": "success", "symbol": "TESTUSDT", "data": [],
    }
    scanner = AltcoinAnomalyScanner(kline_provider=provider)

    assert scanner._rolling_volume_change_ratio("TESTUSDT") is None


def test_scan_market_passes_rolling_volume_ratio_into_anomaly_score():
    provider = BinanceKlineProvider()
    scanner = AltcoinAnomalyScanner(kline_provider=provider)
    captured = {}
    scanner._rolling_volume_change_ratio = lambda symbol: 2.0
    scanner.scan_symbols = lambda symbols, **kwargs: (
        captured.update(kwargs) or {
            "status": "success", "scanned": 1, "error_count": 0,
            "results": [{"symbol": symbols[0], "status": "success"}],
            "alerts": [], "short_executable": False,
        }
    )
    scanner.ticker_source = lambda: {
        "status": "success",
        "data": [{
            "symbol": "TESTUSDT", "quote_volume": 10_000_000,
            "price_change_percent": 5.0, "last_price": 1.0,
        }],
    }
    result = scanner.scan_market(max_symbols=1, min_quote_volume=0)
    assert captured["rolling_volume_change_ratios"] == {"TESTUSDT": 2.0}
    assert result["results"][0]["market_context"]["volume_change_ratio"] == 2.0


def test_scan_market_collects_order_book_history_for_successful_candidates():
    class FakeOrderBookStore:
        def __init__(self):
            self.symbols = []

        def record(self, payload):
            self.symbols.append(payload["symbol"])
            return {
                "status": "baseline_pending",
                "symbol": payload["symbol"],
                "metrics": None,
            }

    scanner = make_scanner()
    store = FakeOrderBookStore()
    scanner.order_book_history_store = store
    scanner.order_book_source = lambda symbol, limit: {
        "status": "success",
        "symbol": symbol,
        "timestamp": 1760000000000,
        "last_update_id": 123,
        "bids": [["0.1", "100"]],
        "asks": [["0.11", "100"]],
    }

    result = scanner.scan_market(max_symbols=2)

    assert result["status"] == "success"
    assert store.symbols == ["DOGEUSDT", "BADUSDT"]
    assert all(
        item["order_book_context"]["status"] == "baseline_pending"
        for item in result["results"]
    )
    assert result["order_book_context_error_count"] == 0


def test_scan_market_marks_order_book_failure_as_partial():
    scanner = make_scanner()
    scanner.order_book_history_store = type(
        "Store",
        (),
        {"record": lambda self, payload: {"status": "baseline_pending"}},
    )()
    scanner.order_book_source = lambda symbol, limit: {
        "status": "error",
        "symbol": symbol,
        "message": "depth unavailable",
    }

    result = scanner.scan_market(max_symbols=1)

    assert result["status"] == "partial"
    assert result["order_book_context_error_count"] == 1
    assert result["results"][0]["order_book_context"]["status"] == "error"


def test_scan_market_builds_v2_score_when_all_fresh_sources_are_available():
    now = int(time.time() * 1000)
    provider = BinanceKlineProvider()

    def candles(symbol, **kwargs):
        if kwargs.get("interval") == "15m":
            day_ms = 86400000
            candle_ms = 900000
            current_day = (now // day_ms) * day_ms
            first_day = current_day - 4 * day_ms
            return {"status": "success", "symbol": symbol, "data": [
                {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
                 "volume": 100.0, "quote_volume": 1000.0,
                 "taker_buy_base_volume": 60.0,
                 "open_time": first_day + index * candle_ms,
                 "close_time": first_day + (index + 1) * candle_ms - 1}
                for index in range(384)
            ]}
        rows = []
        for index in range(877):
            close = 100 + index * 0.002 + (index % 5) * 0.001
            volume = 200 if index >= 865 else 100
            rows.append({
                "open": close - 0.01,
                "high": close + 0.02,
                "low": close - 0.02,
                "close": close,
                "volume": volume,
                "quote_volume": close * volume,
                "taker_buy_base_volume": volume * 0.6,
                "open_time": now - (876 - index) * 300000 - 299999,
                "close_time": now - (876 - index) * 300000,
            })
        return {"status": "success", "symbol": symbol, "data": rows}

    provider.fetch_and_cache = candles

    class FakeOrderBookStore:
        def record(self, payload):
            return {
                "status": "success",
                "symbol": payload["symbol"],
                "snapshot": {"timestamp": now},
                "metrics": {
                    "order_book_depth_change_percent": 10.0,
                    "spread_change_percent": 20.0,
                },
            }

    scanner = AltcoinAnomalyScanner(
        kline_provider=provider,
        ticker_source=lambda: {
            "status": "success",
            "data": [{
                "symbol": "DOGEUSDT",
                "quote_volume": 10_000_000,
                "price_change_percent": 3,
                "last_price": 0.2,
            }],
        },
        leverage_context_source=lambda symbol, **kwargs: {
            "status": "success",
            "symbol": symbol,
            "open_interest_change_percent": 5.0,
            "funding_rate": 0.0005,
            "open_interest_timestamp": now,
            "funding_timestamp": now,
            "leverage_signal": "neutral",
        },
        order_book_history_store=FakeOrderBookStore(),
        order_book_source=lambda symbol, limit: {
            "status": "success",
            "symbol": symbol,
            "timestamp": now,
            "last_update_id": 123,
            "bids": [["0.199", "100"]],
            "asks": [["0.201", "100"]],
        },
        global_long_short_ratio_source=lambda symbol, **kwargs: {
            "status": "success",
            "symbol": symbol,
            "latest": {
                "long_short_ratio": 1.5,
                "long_account": 0.6,
                "short_account": 0.4,
                "timestamp": now,
            },
        },
    )

    result = scanner.scan_market(max_symbols=1, min_quote_volume=0)

    assert result["status"] == "success"
    item = result["results"][0]
    assert item["anomaly_v2"]["status"] == "success"
    assert 0 <= item["anomaly_v2"]["anomaly_score"] <= 100
    assert item["anomaly_v2"]["research_only"] is True
    assert item["anomaly_v2"]["short_executable"] is False


def test_three_day_quote_volume_always_uses_481_15m_candles_for_hourly_scan():
    now = int(time.time() * 1000)
    day_ms = 86400000
    candle_ms = 900000
    current_day = (now // day_ms) * day_ms
    first_day = current_day - 4 * day_ms
    calls = []
    rows_15m = []
    for index in range(384):
        open_time = first_day + index * candle_ms
        rows_15m.append({
            "open": 100.0,
            "high": 101.0,
            "low": 99.0,
            "close": 100.0,
            "volume": 100.0,
            "quote_volume": 1000.0,
            "taker_buy_base_volume": 50.0,
            "open_time": open_time,
            "close_time": open_time + candle_ms - 1,
        })
    rows_1h = [
        {
            "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
            "volume": 1000.0, "quote_volume": 100000.0,
            "taker_buy_base_volume": 500.0,
            "open_time": now - (100 - index) * 3600000,
            "close_time": now - (99 - index) * 3600000 - 1,
        }
        for index in range(100)
    ]

    provider = BinanceKlineProvider()
    def fake_fetch(symbol, **kwargs):
        calls.append(dict(kwargs))
        data = rows_15m if kwargs["interval"] == "15m" else rows_1h
        return {"status": "success", "symbol": symbol, "data": data}

    provider.fetch_and_cache = fake_fetch
    scanner = AltcoinAnomalyScanner(kline_provider=provider)
    result = scanner.scan_symbol("DOGEUSDT", interval="1h", limit=100)

    assert result["status"] == "success"
    assert any(call["interval"] == "15m" and call["limit"] == 481 for call in calls)
    assert result["three_day_quote_volume"]["status"] == "success"
    assert result["three_day_quote_volume"]["historical_day_count"] == 3
    assert result["three_day_quote_volume"]["candle_interval"] == "15m"
    assert result["three_day_quote_volume"]["current_day_quote_usdt"] == 96000.0
    assert result["three_day_quote_volume"]["three_day_average_quote_usdt"] == 96000.0
