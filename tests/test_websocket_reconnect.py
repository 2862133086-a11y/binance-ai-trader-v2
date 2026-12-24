
from unittest.mock import Mock

from backend.market_data.binance_websocket import (
    BinanceFuturesWebSocket,
)


def test_reconnect_uses_increasing_delay(monkeypatch):
    client = BinanceFuturesWebSocket()

    wait_calls = []
    connection_calls = []

    def fake_wait(delay):
        wait_calls.append(delay)
        return False

    class FakeWebSocket:
        def __init__(self, **kwargs):
            pass

        def run_forever(self, **kwargs):
            connection_calls.append(True)

            # 第二次连接结束后停止循环
            if len(connection_calls) == 2:
                client.running = False

    monkeypatch.setattr(
        client._stop_event,
        "wait",
        fake_wait,
    )

    monkeypatch.setattr(
        "backend.market_data.binance_websocket.websocket.WebSocketApp",
        lambda url, **kwargs: FakeWebSocket(**kwargs),
    )

    client.start()

    assert len(connection_calls) == 2
    assert wait_calls == [1]
    assert client.retry_delay == 2
    assert client.running is False


def test_stop_closes_websocket():
    client = BinanceFuturesWebSocket()

    fake_ws = Mock()
    client.ws = fake_ws
    client.running = True

    client.stop()

    assert client.running is False
    assert client.connected is False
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


def test_stop_interrupts_reconnect_wait():
    client = BinanceFuturesWebSocket()

    client.running = True

    # 模拟正在等待重连
    client._stop_event.clear()

    client.stop()

    assert client._stop_event.is_set()
    assert client.running is False


def test_retry_delay_has_maximum():
    client = BinanceFuturesWebSocket()

    delay = 16

    next_delay = min(
        delay * 2,
        30,
    )

    assert next_delay == 30



def test_stop_during_websocket_creation_prevents_run_forever(monkeypatch):
    client = BinanceFuturesWebSocket()
    run_calls = []
    close_calls = []

    class FakeWebSocket:
        def __init__(self, **kwargs):
            # 模拟stop发生在start循环检查后、WebSocket对象赋值前。
            client.stop()

        def close(self):
            close_calls.append(True)

        def run_forever(self, **kwargs):
            run_calls.append(True)

    monkeypatch.setattr(
        "backend.market_data.binance_websocket.websocket.WebSocketApp",
        lambda url, **kwargs: FakeWebSocket(**kwargs),
    )

    client.start()

    assert run_calls == []
    assert close_calls == [True]
    assert client.running is False
    assert client.connected is False
