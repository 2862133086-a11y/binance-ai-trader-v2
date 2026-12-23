
from unittest.mock import Mock

from backend.market_data.binance_websocket import (
    BinanceFuturesWebSocket,
)


def test_reconnect_uses_increasing_delay(monkeypatch):
    client = BinanceFuturesWebSocket()

    sleep_calls = []
    connection_calls = []

    def fake_sleep(delay):
        sleep_calls.append(delay)

    class FakeWebSocket:
        def __init__(self, **kwargs):
            pass

        def run_forever(self, **kwargs):
            connection_calls.append(True)

            # 第二次连接结束后停止循环
            if len(connection_calls) == 2:
                client.running = False

    monkeypatch.setattr(
        "backend.market_data.binance_websocket.time.sleep",
        fake_sleep,
    )

    monkeypatch.setattr(
        "backend.market_data.binance_websocket.websocket.WebSocketApp",
        lambda url, **kwargs: FakeWebSocket(**kwargs),
    )

    client.start()

    assert len(connection_calls) == 2
    assert sleep_calls == [1]
    assert client.retry_delay == 2
    assert client.running is False


def test_stop_closes_websocket():
    client = BinanceFuturesWebSocket()

    fake_ws = Mock()
    client.ws = fake_ws
    client.running = True

    client.stop()

    assert client.running is False
    fake_ws.close.assert_called_once()


def test_start_does_not_create_duplicate_connection(monkeypatch):
    client = BinanceFuturesWebSocket()

    client.running = True

    websocket_app = Mock()

    monkeypatch.setattr(
        "backend.market_data.binance_websocket.websocket.WebSocketApp",
        websocket_app,
    )

    client.start()

    websocket_app.assert_not_called()
    assert client.running is True
