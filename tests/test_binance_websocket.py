
import json
import time
from unittest.mock import Mock

from backend.market_data.binance_websocket import (
    BinanceFuturesWebSocket,
)
from backend.market_data.market_data_cache import (
    MarketDataCache,
)


def allow_timestamp(monkeypatch):
    """让测试中的两层时间戳校验都通过。"""
    monkeypatch.setattr(
        "backend.market_data.binance_websocket.validate_timestamp",
        lambda timestamp, max_delay=30: True,
    )

    monkeypatch.setattr(
        "backend.market_data.data_validator.validate_timestamp",
        lambda timestamp, max_delay=30: True,
    )


def reject_timestamp(monkeypatch):
    """让测试中的两层时间戳校验都拒绝数据。"""
    monkeypatch.setattr(
        "backend.market_data.binance_websocket.validate_timestamp",
        lambda timestamp, max_delay=30: False,
    )

    monkeypatch.setattr(
        "backend.market_data.data_validator.validate_timestamp",
        lambda timestamp, max_delay=30: False,
    )


def make_message(
    symbol="BTCUSDT",
    price="90000",
    timestamp=None,
):
    """生成测试行情，默认使用当前毫秒时间戳。"""

    if timestamp is None:
        timestamp = int(time.time() * 1000)

    return json.dumps({
        "stream": f"{symbol.lower()}@ticker",
        "data": {
            "s": symbol,
            "c": price,
            "E": timestamp,
        },
    })


def test_default_symbols():
    client = BinanceFuturesWebSocket()

    assert client.symbols == ["btcusdt", "ethusdt"]


def test_custom_symbols_are_lowercase():
    client = BinanceFuturesWebSocket(
        symbols=["BTCUSDT", "ETHUSDT"]
    )

    assert client.symbols == ["btcusdt", "ethusdt"]


def test_duplicate_symbols_are_removed():
    client = BinanceFuturesWebSocket(
        symbols=["BTCUSDT", "btcusdt"]
    )

    assert client.symbols == ["btcusdt"]


def test_invalid_symbols_are_rejected():
    for symbols in [
        [],
        ["BTC-USDT"],
        [123],
        "BTCUSDT",
    ]:
        try:
            BinanceFuturesWebSocket(symbols=symbols)
            assert False, f"应该拒绝无效币种：{symbols}"
        except ValueError:
            pass


def test_valid_message_calls_callback(monkeypatch):
    client = BinanceFuturesWebSocket()
    callback = Mock()
    client.on_price = callback

    allow_timestamp(monkeypatch)

    client.on_message(
        None,
        make_message(),
    )

    callback.assert_called_once()

    result = callback.call_args[0][0]

    assert result["symbol"] == "btcusdt"
    assert result["price"] == 90000
    assert result["status"] == "success"
    assert result["price_anomaly"] is False


def test_invalid_price_is_ignored(monkeypatch):
    client = BinanceFuturesWebSocket()
    callback = Mock()
    client.on_price = callback

    allow_timestamp(monkeypatch)

    client.on_message(
        None,
        make_message(price="-1"),
    )

    callback.assert_not_called()


def test_invalid_timestamp_is_ignored(monkeypatch):
    client = BinanceFuturesWebSocket()
    callback = Mock()
    client.on_price = callback

    reject_timestamp(monkeypatch)

    client.on_message(
        None,
        make_message(timestamp=1),
    )

    callback.assert_not_called()


def test_real_timestamp_validation_accepts_current_milliseconds():
    client = BinanceFuturesWebSocket()
    callback = Mock()
    client.on_price = callback

    client.on_message(
        None,
        make_message(),
    )

    callback.assert_called_once()


def test_real_timestamp_validation_rejects_stale_timestamp():
    client = BinanceFuturesWebSocket()
    callback = Mock()
    client.on_price = callback

    stale_timestamp = int(time.time() * 1000) - 60000

    client.on_message(
        None,
        make_message(timestamp=stale_timestamp),
    )

    callback.assert_not_called()

    assert (
        client.market_data_cache.get_latest_price("BTCUSDT")
        is None
    )


def test_real_timestamp_validation_rejects_future_timestamp():
    client = BinanceFuturesWebSocket()
    callback = Mock()
    client.on_price = callback

    future_timestamp = int(time.time() * 1000) + 60000

    client.on_message(
        None,
        make_message(timestamp=future_timestamp),
    )

    callback.assert_not_called()

    assert (
        client.market_data_cache.get_latest_price("BTCUSDT")
        is None
    )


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

    allow_timestamp(monkeypatch)

    client.on_message(
        None,
        make_message(),
    )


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


def test_unsubscribed_symbol_is_ignored(monkeypatch):
    client = BinanceFuturesWebSocket(
        symbols=["BTCUSDT"]
    )

    callback = Mock()
    client.on_price = callback

    allow_timestamp(monkeypatch)

    client.on_message(
        None,
        make_message(symbol="ETHUSDT"),
    )

    callback.assert_not_called()


def test_duplicate_timestamp_is_ignored(monkeypatch):
    client = BinanceFuturesWebSocket()
    callback = Mock()
    client.on_price = callback

    allow_timestamp(monkeypatch)

    message = make_message()

    client.on_message(None, message)
    client.on_message(None, message)

    assert callback.call_count == 1


def test_older_timestamp_is_ignored(monkeypatch):
    client = BinanceFuturesWebSocket()
    callback = Mock()
    client.on_price = callback

    allow_timestamp(monkeypatch)

    timestamp = 1760000000000

    client.on_message(
        None,
        make_message(timestamp=timestamp),
    )

    client.on_message(
        None,
        make_message(
            price="89900",
            timestamp=timestamp - 1000,
        ),
    )

    assert callback.call_count == 1


def test_subscription_url_contains_all_symbols(monkeypatch):
    client = BinanceFuturesWebSocket(
        symbols=["BTCUSDT", "ETHUSDT"]
    )

    fake_ws = Mock()

    def fake_websocket_app(url, **kwargs):
        assert "btcusdt@ticker" in url
        assert "ethusdt@ticker" in url
        return fake_ws

    fake_ws.run_forever.side_effect = (
        lambda **kwargs: setattr(client, "running", False)
    )

    monkeypatch.setattr(
        "backend.market_data.binance_websocket.websocket.WebSocketApp",
        fake_websocket_app,
    )

    client.start()

    fake_ws.run_forever.assert_called_once()
    assert client.running is False


def test_websocket_creates_default_cache():
    client = BinanceFuturesWebSocket()

    assert isinstance(
        client.market_data_cache,
        MarketDataCache,
    )


def test_websocket_accepts_external_cache():
    cache = MarketDataCache()

    client = BinanceFuturesWebSocket(
        market_data_cache=cache
    )

    assert client.market_data_cache is cache


def test_websocket_rejects_invalid_cache():
    try:
        BinanceFuturesWebSocket(
            market_data_cache={}
        )
        assert False, "应该拒绝无效缓存对象"
    except ValueError:
        pass


def test_valid_message_updates_cache(monkeypatch):
    client = BinanceFuturesWebSocket()

    allow_timestamp(monkeypatch)

    client.on_message(
        None,
        make_message(price="90000"),
    )

    assert (
        client.market_data_cache.get_latest_price("BTCUSDT")
        == 90000
    )


def test_multiple_symbols_update_independent_cache(monkeypatch):
    client = BinanceFuturesWebSocket()

    allow_timestamp(monkeypatch)

    client.on_message(
        None,
        make_message(
            symbol="BTCUSDT",
            price="90000",
        ),
    )

    client.on_message(
        None,
        make_message(
            symbol="ETHUSDT",
            price="3000",
            timestamp=1760000001000,
        ),
    )

    assert (
        client.market_data_cache.get_latest_price("BTCUSDT")
        == 90000
    )

    assert (
        client.market_data_cache.get_latest_price("ETHUSDT")
        == 3000
    )


def test_invalid_message_does_not_update_cache(monkeypatch):
    client = BinanceFuturesWebSocket()

    reject_timestamp(monkeypatch)

    client.on_message(
        None,
        make_message(price="90000"),
    )

    assert (
        client.market_data_cache.get_latest_price("BTCUSDT")
        is None
    )


def test_external_cache_receives_websocket_price(monkeypatch):
    cache = MarketDataCache()

    client = BinanceFuturesWebSocket(
        market_data_cache=cache
    )

    allow_timestamp(monkeypatch)

    client.on_message(
        None,
        make_message(price="91000"),
    )

    assert cache.get_latest_price("BTCUSDT") == 91000


# ==============================
# 以下是新增的异常价格测试
# ==============================


def test_price_anomaly_is_not_written_to_cache(monkeypatch):
    """首次出现异常跳变，不应污染正常行情缓存。"""

    client = BinanceFuturesWebSocket(
        anomaly_threshold_pct=0.05
    )

    callback = Mock()
    client.on_price = callback

    allow_timestamp(monkeypatch)

    timestamp = 1760000000000

    # 建立正常价格基准
    client.on_message(
        None,
        make_message(
            price="90000",
            timestamp=timestamp,
        ),
    )

    assert (
        client.market_data_cache.get_latest_price("BTCUSDT")
        == 90000
    )

    # 价格突然上涨超过 5%
    client.on_message(
        None,
        make_message(
            price="100000",
            timestamp=timestamp + 1000,
        ),
    )

    # 正常缓存仍然保留原价格
    assert (
        client.market_data_cache.get_latest_price("BTCUSDT")
        == 90000
    )

    # 异常行情应通过回调报告
    result = callback.call_args_list[-1][0][0]

    assert result["price"] == 100000
    assert result["price_anomaly"] is True
    assert result["status"] == "anomaly"


def test_confirmed_price_change_updates_cache(monkeypatch):
    """连续两次接近的新价格应确认真实价格变化。"""

    client = BinanceFuturesWebSocket(
        anomaly_threshold_pct=0.05
    )

    callback = Mock()
    client.on_price = callback

    allow_timestamp(monkeypatch)

    timestamp = 1760000000000

    client.on_message(
        None,
        make_message(
            price="90000",
            timestamp=timestamp,
        ),
    )

    # 第一次异常跳变，暂不写入缓存
    client.on_message(
        None,
        make_message(
            price="100000",
            timestamp=timestamp + 1000,
        ),
    )

    assert (
        client.market_data_cache.get_latest_price("BTCUSDT")
        == 90000
    )

    # 第二次价格与异常候选价格接近，确认新价格区间
    client.on_message(
        None,
        make_message(
            price="100500",
            timestamp=timestamp + 2000,
        ),
    )

    assert (
        client.market_data_cache.get_latest_price("BTCUSDT")
        == 100500
    )

    result = callback.call_args_list[-1][0][0]

    assert result["price"] == 100500
    assert result["price_anomaly"] is False
    assert result["status"] == "success"


def test_price_recovery_clears_anomaly_candidate(monkeypatch):
    """异常候选之后价格恢复，应取消异常候选。"""

    client = BinanceFuturesWebSocket(
        anomaly_threshold_pct=0.05
    )

    callback = Mock()
    client.on_price = callback

    allow_timestamp(monkeypatch)

    timestamp = 1760000000000

    client.on_message(
        None,
        make_message(
            price="90000",
            timestamp=timestamp,
        ),
    )

    # 出现异常跳变
    client.on_message(
        None,
        make_message(
            price="100000",
            timestamp=timestamp + 1000,
        ),
    )

    assert (
        client.market_data_cache.get_latest_price("BTCUSDT")
        == 90000
    )

    # 价格恢复到原有区间
    client.on_message(
        None,
        make_message(
            price="90500",
            timestamp=timestamp + 2000,
        ),
    )

    assert (
        client.market_data_cache.get_latest_price("BTCUSDT")
        == 90500
    )

    result = callback.call_args_list[-1][0][0]

    assert result["price_anomaly"] is False
    assert result["status"] == "success"


def test_anomaly_threshold_none_keeps_existing_behavior(monkeypatch):
    """未配置异常阈值时，不启用价格跳变过滤。"""

    client = BinanceFuturesWebSocket()

    allow_timestamp(monkeypatch)

    timestamp = 1760000000000

    client.on_message(
        None,
        make_message(
            price="90000",
            timestamp=timestamp,
        ),
    )

    client.on_message(
        None,
        make_message(
            price="100000",
            timestamp=timestamp + 1000,
        ),
    )

    assert (
        client.market_data_cache.get_latest_price("BTCUSDT")
        == 100000
    )
def test_anomaly_candidate_is_not_replaced_by_later_jumps(monkeypatch):
    """连续异常跳变不应不断覆盖最初的候选价格。"""

    client = BinanceFuturesWebSocket(
        anomaly_threshold_pct=0.05
    )

    callback = Mock()
    client.on_price = callback

    allow_timestamp(monkeypatch)

    timestamp = 1760000000000

    # 建立正常价格基准
    client.on_message(
        None,
        make_message(
            price="90000",
            timestamp=timestamp,
        ),
    )

    # 第一次异常跳变
    client.on_message(
        None,
        make_message(
            price="100000",
            timestamp=timestamp + 1000,
        ),
    )

    # 第二次继续异常跳变
    client.on_message(
        None,
        make_message(
            price="110000",
            timestamp=timestamp + 2000,
        ),
    )

    # 最初的异常候选价格应该仍然是 100000
    assert client.anomaly_candidates["btcusdt"] == 100000

    # 正常缓存不能被异常价格污染
    assert (
        client.market_data_cache.get_latest_price("BTCUSDT")
        == 90000
    )

def test_anomaly_candidate_expires_after_timeout(monkeypatch):
    """异常候选超过10秒未确认，应当失效并重新建立候选。"""

    client = BinanceFuturesWebSocket(
        anomaly_threshold_pct=0.05
    )

    callback = Mock()
    client.on_price = callback

    allow_timestamp(monkeypatch)

    # 模拟单调时钟
    current_time = [100.0]

    monkeypatch.setattr(
        time,
        "monotonic",
        lambda: current_time[0],
    )

    timestamp = 1760000000000

    # 建立正常价格基准
    client.on_message(
        None,
        make_message(
            price="90000",
            timestamp=timestamp,
        ),
    )

    # 第一次异常价格
    client.on_message(
        None,
        make_message(
            price="100000",
            timestamp=timestamp + 1000,
        ),
    )

    assert client.anomaly_candidates["btcusdt"] == 100000

    # 时间经过11秒，超过10秒有效期
    current_time[0] = 111.0

    # 新的异常价格应重新建立候选
    client.on_message(
        None,
        make_message(
            price="110000",
            timestamp=timestamp + 2000,
        ),
    )

    assert client.anomaly_candidates["btcusdt"] == 110000

    # 缓存仍然不能被异常价格污染
    assert (
        client.market_data_cache.get_latest_price("BTCUSDT")
        == 90000
    )
def test_anomaly_price_does_not_pollute_market_monitor():
    client = BinanceFuturesWebSocket(
        symbols=["BTCUSDT"],
        anomaly_threshold_pct=0.05,
    )

    client.on_message(
        None,
        make_message(
            symbol="BTCUSDT",
            price="90000",
        ),
    )

    client.on_message(
        None,
        make_message(
            symbol="BTCUSDT",
            price="100000",
        ),
    )

    assert client.last_prices["btcusdt"] == 90000.0

    assert (
        client.market_monitor.last_prices["BTCUSDT"]
        == 90000.0
    )



def test_websocket_gap_blocks_ticks_until_rest_reconciliation(monkeypatch):
    client = BinanceFuturesWebSocket(max_event_gap_ms=1000)
    callback = Mock()
    gap_callback = Mock()
    client.on_price = callback
    client.on_gap = gap_callback
    allow_timestamp(monkeypatch)

    base = 1760000000000
    client.on_message(None, make_message(price="90000", timestamp=base))
    assert client.market_data_cache.get_latest_price("BTCUSDT") == 90000

    # A long event-time gap is surfaced and not trusted as a fresh cache update.
    client.on_message(
        None, make_message(price="91000", timestamp=base + 5000),
    )
    assert client.market_data_cache.get_latest_price("BTCUSDT") == 90000
    assert callback.call_args_list[-1][0][0]["status"] == "gap"
    gap_callback.assert_called_once()
    assert gap_callback.call_args[0][0]["requires_rest_reconciliation"] is True

    # Subsequent websocket ticks remain blocked until a REST snapshot is accepted.
    client.on_message(
        None, make_message(price="92000", timestamp=base + 6000),
    )
    assert client.market_data_cache.get_latest_price("BTCUSDT") == 90000
    assert callback.call_args_list[-1][0][0]["status"] == "gap_pending"

    reconciled = client.reconcile_symbol("BTCUSDT", "91500", base + 6500)
    assert reconciled["status"] == "reconciled"
    assert client.market_data_cache.get_latest_price("BTCUSDT") == 91500
    assert "btcusdt" not in client.gap_pending

    client.on_message(
        None, make_message(price="91600", timestamp=base + 7000),
    )
    assert client.market_data_cache.get_latest_price("BTCUSDT") == 91600
    assert callback.call_args_list[-1][0][0]["status"] == "success"


def test_websocket_gap_callback_failure_does_not_restore_trust(monkeypatch):
    client = BinanceFuturesWebSocket(max_event_gap_ms=1000)
    client.on_gap = Mock(side_effect=RuntimeError("callback failed"))
    allow_timestamp(monkeypatch)
    base = 1760000000000

    client.on_message(None, make_message(price="90000", timestamp=base))
    client.on_message(
        None, make_message(price="95000", timestamp=base + 5000),
    )

    assert client.market_data_cache.get_latest_price("BTCUSDT") == 90000
    assert "btcusdt" in client.gap_pending


def test_websocket_reconciliation_rejects_invalid_or_unsubscribed_data(monkeypatch):
    import pytest

    client = BinanceFuturesWebSocket(symbols=["BTCUSDT"])
    allow_timestamp(monkeypatch)

    with pytest.raises(ValueError, match="未订阅"):
        client.reconcile_symbol("ETHUSDT", 3000, 1760000000000)
    with pytest.raises(ValueError, match="价格无效"):
        client.reconcile_symbol("BTCUSDT", 0, 1760000000000)
    with pytest.raises(ValueError, match="时间戳无效"):
        client.reconcile_symbol("BTCUSDT", 90000, True)


def test_websocket_rejects_invalid_gap_threshold():
    import pytest

    for value in [True, 0, -1, 999, 1000.5, "5000"]:
        with pytest.raises(ValueError):
            BinanceFuturesWebSocket(max_event_gap_ms=value)



def test_reconcile_from_public_rest_restores_gap_with_verified_snapshot(monkeypatch):
    client = BinanceFuturesWebSocket(max_event_gap_ms=1000)
    allow_timestamp(monkeypatch)
    base = 1760000000000
    client.on_message(None, make_message(price="90000", timestamp=base))
    client.on_message(
        None, make_message(price="95000", timestamp=base + 5000),
    )
    assert client.market_data_cache.get_latest_price("BTCUSDT") == 90000

    result = client.reconcile_from_public_rest(
        "BTCUSDT",
        price_fetcher=lambda symbol: {
            "symbol": symbol,
            "price": "93000",
            "timestamp": base + 5500,
            "status": "success",
        },
    )
    assert result["status"] == "reconciled"
    assert client.market_data_cache.get_latest_price("BTCUSDT") == 93000
    assert "btcusdt" not in client.gap_pending


def test_reconcile_from_public_rest_failure_keeps_gap_blocked(monkeypatch):
    import pytest

    client = BinanceFuturesWebSocket(max_event_gap_ms=1000)
    allow_timestamp(monkeypatch)
    base = 1760000000000
    client.on_message(None, make_message(price="90000", timestamp=base))
    client.on_message(
        None, make_message(price="95000", timestamp=base + 5000),
    )

    with pytest.raises(RuntimeError, match="快照获取失败"):
        client.reconcile_from_public_rest(
            "BTCUSDT",
            price_fetcher=lambda symbol: {"status": "error", "symbol": symbol},
        )
    assert "btcusdt" in client.gap_pending
    assert client.market_data_cache.get_latest_price("BTCUSDT") == 90000


def test_reconcile_from_public_rest_rejects_mismatched_symbol(monkeypatch):
    import pytest

    client = BinanceFuturesWebSocket(symbols=["BTCUSDT"])
    allow_timestamp(monkeypatch)
    with pytest.raises(RuntimeError, match="交易对不匹配"):
        client.reconcile_from_public_rest(
            "BTCUSDT",
            price_fetcher=lambda symbol: {
                "status": "success", "symbol": "ETHUSDT",
                "price": 3000, "timestamp": 1760000000000,
            },
        )


def test_disconnect_quarantines_all_ticker_prices_until_rest_reconciliation(monkeypatch):
    client = BinanceFuturesWebSocket(symbols=["BTCUSDT", "ETHUSDT"])
    callback = Mock()
    gap_callback = Mock()
    client.on_price = callback
    client.on_gap = gap_callback
    allow_timestamp(monkeypatch)
    base = 1760000000000

    client.on_message(None, make_message("BTCUSDT", "90000", base))
    client.on_message(None, make_message("ETHUSDT", "3000", base + 1))
    assert client.market_data_cache.get_latest_price("BTCUSDT") == 90000
    assert client.market_data_cache.get_latest_price("ETHUSDT") == 3000

    client.on_close(None, 1006, "network lost")

    assert client.connected is False
    assert client.market_data_cache.get_latest_price("BTCUSDT") is None
    assert client.market_data_cache.get_latest_price("ETHUSDT") is None
    assert client.gap_pending == {"btcusdt", "ethusdt"}
    assert gap_callback.call_count == 2
    assert all(
        item.args[0]["requires_rest_reconciliation"] is True
        for item in gap_callback.call_args_list
    )

    # Reconnected stream ticks are not trusted until each symbol is reconciled.
    client.on_open(None)
    client.on_message(None, make_message("BTCUSDT", "91000", base + 2000))
    assert client.market_data_cache.get_latest_price("BTCUSDT") is None
    assert callback.call_args_list[-1].args[0]["status"] == "gap_pending"

    client.reconcile_symbol("BTCUSDT", "90500", base + 2500)
    assert client.market_data_cache.get_latest_price("BTCUSDT") == 90500
    assert "btcusdt" not in client.gap_pending
    assert "ethusdt" in client.gap_pending


def test_websocket_error_invalidates_only_latest_price_not_historical_klines(monkeypatch):
    cache = MarketDataCache()
    client = BinanceFuturesWebSocket(
        symbols=["BTCUSDT"], market_data_cache=cache,
    )
    allow_timestamp(monkeypatch)
    client.on_message(None, make_message("BTCUSDT", "90000", 1760000000000))
    cache.add_kline("BTCUSDT", {
        "open": 1, "high": 2, "low": 1, "close": 2,
        "volume": 10, "open_time": 1760000000000,
        "close_time": 1760000000999, "interval": "1m",
    })
    assert cache.get_latest_price("BTCUSDT") == 90000

    client.on_error(None, RuntimeError("connection reset"))

    assert cache.get_latest_price("BTCUSDT") is None
    assert len(cache.get_klines("BTCUSDT", interval="1m")) == 1
    assert "btcusdt" in client.gap_pending


def test_rest_reconciliation_failure_keeps_ticker_quarantined(monkeypatch):
    client = BinanceFuturesWebSocket(symbols=["BTCUSDT"])
    allow_timestamp(monkeypatch)
    client.on_message(None, make_message("BTCUSDT", "90000", 1760000000000))
    client.on_close(None, 1006, "disconnect")
    monkeypatch.setattr(
        "backend.market_data.binance_websocket.validate_timestamp",
        lambda timestamp, max_delay=30: timestamp != 1,
    )

    try:
        client.reconcile_symbol("BTCUSDT", "91000", 1)
        assert False, "过期 REST 快照必须被拒绝"
    except ValueError:
        pass

    client.on_message(None, make_message("BTCUSDT", "92000", 1760000002000))
    assert client.market_data_cache.get_latest_price("BTCUSDT") is None
    assert "btcusdt" in client.gap_pending


def test_socket_loop_exit_without_close_callback_quarantines_cached_price(monkeypatch):
    client = BinanceFuturesWebSocket(symbols=["BTCUSDT"])
    allow_timestamp(monkeypatch)
    client.on_message(None, make_message("BTCUSDT", "90000", 1760000000000))
    assert client.market_data_cache.get_latest_price("BTCUSDT") == 90000

    fake_ws = Mock()
    fake_ws.run_forever.side_effect = lambda **kwargs: setattr(client, "running", False)
    monkeypatch.setattr(
        "backend.market_data.binance_websocket.websocket.WebSocketApp",
        lambda url, **kwargs: fake_ws,
    )

    client.start()

    assert client.market_data_cache.get_latest_price("BTCUSDT") is None
    assert "btcusdt" in client.gap_pending


def test_queued_ticker_callback_is_fenced_if_disconnect_occurs_before_dispatch(monkeypatch):
    price_callback = Mock()
    client = BinanceFuturesWebSocket(
        symbols=["BTCUSDT"],
        on_price=price_callback,
    )
    allow_timestamp(monkeypatch)
    client.last_timestamps["btcusdt"] = 1760000000000
    client.market_monitor.record_price("btcusdt", 90000)

    def disconnect_after_gap_notification(payload):
        client.on_close(None, 1006, "disconnect before callback dispatch")

    client.on_gap = disconnect_after_gap_notification
    client.on_message(
        None,
        make_message("BTCUSDT", "90100", 1760000020000),
    )

    assert client.market_data_cache.get_latest_price("BTCUSDT") is None
    assert "btcusdt" in client.gap_pending
    price_callback.assert_not_called()
