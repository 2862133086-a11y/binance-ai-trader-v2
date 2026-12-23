
import json
from unittest.mock import Mock

from backend.market_data.binance_websocket import (
    BinanceFuturesWebSocket,
)


def test_default_symbols():
    client = BinanceFuturesWebSocket()

    assert client.symbols == ["btcusdt", "ethusdt"]


def test_custom_symbols_are_lowercase():
    client = BinanceFuturesWebSocket(
        symbols=["BTCUSDT", "ETHUSDT"]
    )

    assert client.symbols == ["btcusdt", "ethusdt"]


def test_valid_message_calls_callback(monkeypatch):
    client = BinanceFuturesWebSocket()
    callback = Mock()
    client.on_price = callback

    monkeypatch.setattr(
        "backend.market_data.binance_websocket.validate_timestamp",
        lambda timestamp, max_delay=30: True,
    )

    message = json.dumps({
        "stream": "btcusdt@ticker",
        "data": {
            "s": "BTCUSDT",
            "c": "90000.5",
            "E": 1760000000000,
        },
    })

    client.on_message(None, message)

    callback.assert_called_once()

    result = callback.call_args[0][0]

    assert result["symbol"] == "BTCUSDT"
    assert result["price"] == 90000.5
    assert result["status"] == "success"


def test_invalid_price_is_ignored(monkeypatch):
    client = BinanceFuturesWebSocket()
    callback = Mock()
    client.on_price = callback

    monkeypatch.setattr(
        "backend.market_data.binance_websocket.validate_timestamp",
        lambda timestamp, max_delay=30: True,
    )

    message = json.dumps({
        "data": {
            "s": "BTCUSDT",
            "c": "-1",
            "E": 1760000000000,
        },
    })

    client.on_message(None, message)

    callback.assert_not_called()


def test_invalid_timestamp_is_ignored(monkeypatch):
    client = BinanceFuturesWebSocket()
    callback = Mock()
    client.on_price = callback

    monkeypatch.setattr(
        "backend.market_data.binance_websocket.validate_timestamp",
        lambda timestamp, max_delay=30: False,
    )

    message = json.dumps({
        "data": {
            "s": "BTCUSDT",
            "c": "90000",
            "E": 1,
        },
    })

    client.on_message(None, message)

    callback.assert_not_called()


def test_invalid_json_does_not_crash():
    client = BinanceFuturesWebSocket()
    callback = Mock()
    client.on_price = callback

    client.on_message(None, "invalid json")

    callback.assert_not_called()


def test_callback_error_does_not_crash(monkeypatch):
    client = BinanceFuturesWebSocket()

    def broken_callback(data):
        raise RuntimeError("测试回调异常")

    client.on_price = broken_callback

    monkeypatch.setattr(
        "backend.market_data.binance_websocket.validate_timestamp",
        lambda timestamp, max_delay=30: True,
    )

    message = json.dumps({
        "data": {
            "s": "BTCUSDT",
            "c": "90000",
            "E": 1760000000000,
        },
    })

    client.on_message(None, message)


def test_non_dict_payload_is_ignored():
    client = BinanceFuturesWebSocket()
    callback = Mock()
    client.on_price = callback

    client.on_message(None, json.dumps([]))

    callback.assert_not_called()


def test_non_dict_data_is_ignored():
    client = BinanceFuturesWebSocket()
    callback = Mock()
    client.on_price = callback

    client.on_message(
        None,
        json.dumps({"data": []}),
    )

    callback.assert_not_called()


def test_subscription_url_contains_all_symbols(monkeypatch):
    client = BinanceFuturesWebSocket(
        symbols=["BTCUSDT", "ETHUSDT"]
    )

    fake_ws = Mock()

    def fake_websocket_app(url, **kwargs):
        assert "btcusdt@ticker" in url
        assert "ethusdt@ticker" in url

        # 模拟一次连接结束，并主动停止循环
        client.running = False

        return fake_ws

    monkeypatch.setattr(
        "backend.market_data.binance_websocket.websocket.WebSocketApp",
        fake_websocket_app,
    )

    fake_ws.run_forever.return_value = None

    client.start()

    fake_ws.run_forever.assert_called_once()
    assert client.running is False
