from fastapi.testclient import TestClient
from types import SimpleNamespace
import time

from backend.api.app import create_app


class FakeEquityProvider:
    def get_latest_quotes(self, symbols):
        return {
            "feed": "iex",
            "asset_class": "us_equity",
            "quotes": [{
                "symbol": symbol, "status": "success", "price": 100.5,
                "bid": 100.4, "ask": 100.6, "timestamp": 1798212600000,
                "source": "alpaca_iex",
            } for symbol in symbols],
        }


def test_equity_quotes_endpoint_requires_login_and_returns_only_market_data(auth_manager, authenticated_client_factory):
    app = create_app(equity_market_data_provider=FakeEquityProvider(), auth_manager=auth_manager)
    client = authenticated_client_factory(app)
    response = client.get("/api/v1/equities/quotes?symbols=SPY,QQQ")
    assert response.status_code == 200
    payload = response.json()
    assert payload["asset_class"] == "us_equity"
    assert [item["symbol"] for item in payload["quotes"]] == ["SPY", "QQQ"]
    assert "orders" not in payload


def test_equity_quotes_endpoint_fails_closed_without_provider(auth_manager, authenticated_client_factory):
    client = authenticated_client_factory(create_app(auth_manager=auth_manager))
    response = client.get("/api/v1/equities/quotes")
    assert response.status_code == 503


def test_equity_quotes_endpoint_rejects_duplicate_or_too_many_symbols(auth_manager, authenticated_client_factory):
    client = authenticated_client_factory(create_app(equity_market_data_provider=FakeEquityProvider(), auth_manager=auth_manager))
    assert client.get("/api/v1/equities/quotes?symbols=SPY,SPY").status_code == 422
    assert client.get(
        "/api/v1/equities/quotes?symbols=" + ",".join(["AAPL"] * 31),
    ).status_code == 422



class FakeCrossMarketEquityProvider(FakeEquityProvider):
    feed = "iex"

    def __init__(self, rows):
        self.rows = rows

    def get_bars(self, symbols, **kwargs):
        return {symbols[0]: self.rows}


def test_cross_market_context_uses_only_exactly_aligned_closed_bars(auth_manager, authenticated_client_factory):
    start = int(time.time() * 1000) - 30 * 300_000
    crypto_rows = [
        {"open_time": start + i * 300_000, "close": 100.0 + i}
        for i in range(25)
    ]
    equity_rows = [
        {"open_time": start + i * 300_000, "close": 50.0 + i * 0.5}
        for i in range(25)
    ]
    service = SimpleNamespace(kline_provider=SimpleNamespace(
        fetch_klines=lambda *args, **kwargs: crypto_rows,
    ))
    provider = FakeCrossMarketEquityProvider(equity_rows)
    client = authenticated_client_factory(create_app(
        service=service,
        equity_market_data_provider=provider,
        auth_manager=auth_manager,
    ))
    response = client.get(
        "/api/v1/market-data/cross-market-context?crypto_symbol=BTCUSDT&equity_symbol=SPY&interval=5m&limit=60",
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["research_only"] is True
    assert payload["capital_flow_inference"] is False
    assert payload["matched_observations"] >= 20


def test_cross_market_context_fails_closed_without_equity_provider(auth_manager, authenticated_client_factory):
    client = authenticated_client_factory(create_app(
        service=SimpleNamespace(kline_provider=SimpleNamespace()),
        auth_manager=auth_manager,
    ))
    response = client.get(
        "/api/v1/market-data/cross-market-context",
    )
    assert response.status_code == 503
