import time

from backend.market_data.public_api_smoke_test import (
    main,
    run_public_api_smoke_test,
)


class FakeKlineProvider:
    def fetch_klines(self, **kwargs):
        return {
            "status": "success",
            "symbol": kwargs["symbol"],
            "data": [
                {"open": 100, "high": 101, "low": 99, "close": 100},
                {"open": 100, "high": 102, "low": 99, "close": 101},
            ],
        }


def good_sources():
    return {
        "price_source": lambda symbol: {
            "status": "success",
            "symbol": symbol,
            "price": 100.0,
            "timestamp": time.time(),
        },
        "order_book_source": lambda symbol: {
            "status": "success",
            "symbol": symbol,
            "bids": [[99.9, 10]],
            "asks": [[100.1, 10]],
            "last_update_id": 123,
            "timestamp": time.time(),
        },
        "ticker_source": lambda: {
            "status": "success",
            "data": [{
                "symbol": "BTCUSDT",
                "quote_volume": 1000000,
                "price_change_percent": 2.5,
                "last_price": 100,
            }],
        },
        "kline_provider": FakeKlineProvider(),
        "leverage_context_source": lambda symbol, **kwargs: {
            "status": "success",
            "symbol": symbol,
            "open_interest_change_percent": 1.0,
            "funding_rate": 0.0001,
            "leverage_signal": "neutral",
        },
    }


def test_public_api_smoke_test_success_without_real_trading():
    result = run_public_api_smoke_test(
        "BTCUSDT",
        **good_sources(),
    )

    assert result["status"] == "success"
    assert result["passed_checks"] == 5
    assert result["total_checks"] == 5
    assert result["real_trading_enabled"] is False


def test_public_api_smoke_test_reports_partial_failures():
    sources = good_sources()
    sources["price_source"] = lambda symbol: {
        "status": "error",
        "message": "ticker unavailable",
    }

    result = run_public_api_smoke_test(
        "BTCUSDT",
        **sources,
    )

    assert result["status"] == "partial"
    assert result["passed_checks"] == 4
    assert result["checks"]["price"]["status"] == "error"


def test_public_api_smoke_test_reports_total_failure():
    class BrokenProvider:
        def fetch_klines(self, **kwargs):
            raise RuntimeError("klines unavailable")

    result = run_public_api_smoke_test(
        "BTCUSDT",
        price_source=lambda symbol: {"status": "error"},
        order_book_source=lambda symbol: {"status": "error"},
        ticker_source=lambda: {"status": "error", "data": []},
        leverage_context_source=lambda symbol, **kwargs: {
            "status": "error",
            "symbol": symbol,
            "message": "leverage data unavailable",
        },
        kline_provider=BrokenProvider(),
    )

    assert result["status"] == "error"
    assert result["passed_checks"] == 0


def test_public_api_smoke_test_rejects_invalid_symbol():
    result = run_public_api_smoke_test("BTC/USDT")

    assert result["status"] == "error"
    assert result["checks"] == {}
    assert result["real_trading_enabled"] is False


def test_public_api_smoke_test_rejects_invalid_ticker_statistics():
    sources = good_sources()
    sources["ticker_source"] = lambda: {
        "status": "success",
        "data": [{
            "symbol": "BTCUSDT",
            "quote_volume": True,
            "price_change_percent": 2.5,
            "last_price": 100,
        }],
    }

    result = run_public_api_smoke_test(
        "BTCUSDT",
        **sources,
    )

    assert result["status"] == "partial"
    assert result["checks"]["ticker_24h"]["status"] == "error"


def test_public_api_smoke_test_handles_provider_exception():
    class BrokenProvider:
        def fetch_klines(self, **kwargs):
            raise RuntimeError("klines unavailable")

    sources = good_sources()
    sources["kline_provider"] = BrokenProvider()

    result = run_public_api_smoke_test(
        "BTCUSDT",
        **sources,
    )

    assert result["status"] == "partial"
    assert result["checks"]["klines_5m"]["status"] == "error"



def test_public_api_smoke_cli_returns_nonzero_when_any_check_fails(
    monkeypatch,
):
    import sys

    monkeypatch.setattr(
        sys,
        "argv",
        ["public_api_smoke_test", "--symbol", "BTCUSDT"],
    )
    monkeypatch.setattr(
        "backend.market_data.public_api_smoke_test.run_public_api_smoke_test",
        lambda symbol: {
            "status": "partial",
            "symbol": symbol,
            "passed_checks": 3,
            "total_checks": 4,
        },
    )

    import pytest
    with pytest.raises(SystemExit) as error:
        main()

    assert error.value.code == 1
