from fastapi.testclient import TestClient

from backend.api.app import create_app


READ_KEY = "read-only-test-key-that-is-long-enough"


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


def test_equity_quotes_endpoint_requires_read_auth_and_returns_only_market_data():
    app = create_app(
        api_keys=[READ_KEY],
        equity_market_data_provider=FakeEquityProvider(),
    )
    client = TestClient(app)
    assert client.get("/api/v1/equities/quotes").status_code == 401
    response = client.get(
        "/api/v1/equities/quotes?symbols=SPY,QQQ",
        headers={"Authorization": f"Bearer {READ_KEY}"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["asset_class"] == "us_equity"
    assert [item["symbol"] for item in payload["quotes"]] == ["SPY", "QQQ"]
    assert "orders" not in payload


def test_equity_quotes_endpoint_fails_closed_without_provider():
    client = TestClient(create_app(api_keys=[READ_KEY]))
    response = client.get(
        "/api/v1/equities/quotes",
        headers={"Authorization": f"Bearer {READ_KEY}"},
    )
    assert response.status_code == 503


def test_equity_quotes_endpoint_rejects_duplicate_or_too_many_symbols():
    client = TestClient(create_app(
        api_keys=[READ_KEY],
        equity_market_data_provider=FakeEquityProvider(),
    ))
    headers = {"Authorization": f"Bearer {READ_KEY}"}
    assert client.get("/api/v1/equities/quotes?symbols=SPY,SPY", headers=headers).status_code == 422
    assert client.get(
        "/api/v1/equities/quotes?symbols=" + ",".join(["AAPL"] * 31),
        headers=headers,
    ).status_code == 422
