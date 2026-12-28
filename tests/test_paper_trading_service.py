import math
import os
import tempfile
import threading
import pytest
import time

from backend.market_data.kline_provider import BinanceKlineProvider
from backend.market_data.market_data_monitor import MarketDataMonitor
from backend.market_data.alert_dispatcher import MarketAlertDispatcher
from backend.trading.paper_order_state import PaperOrderStateStore
from backend.trading.paper_trader import PaperTrader
from backend.trading.trading_engine import TradingEngine
from backend.trading.paper_trading_service import (
    PaperTradingService,
    _build_open_v2_notional_evidence,
)
from backend.risk.market_event_filter import MarketEventRiskFilter


def make_trending_klines():
    interval_ms = 300_000
    now_ms = int(time.time() * 1000)
    first_open_time = (
        now_ms // interval_ms - 100
    ) * interval_ms

    klines = []

    for index in range(100):
        close = (
            100
            + index * 0.1
            + 2 * math.sin(index * math.pi / 5)
        )
        open_time = first_open_time + index * interval_ms

        klines.append({
            "open_time": open_time,
            "close_time": open_time + interval_ms - 1,
            "open": close,
            "high": close + 0.5,
            "low": close - 0.5,
            "close": close,
            "volume": 1000,
        })

    return klines


def make_order_book(symbol, mid):
    return {
        "symbol": symbol,
        "status": "success",
        "timestamp": int(time.time() * 1000),
        "last_update_id": 1,
        "bids": [
            [str(mid - 0.01), "1000"],
            [str(mid - 0.10), "1000"],
        ],
        "asks": [
            [str(mid + 0.01), "1000"],
            [str(mid + 0.10), "1000"],
        ],
    }


def make_verified_contract_metadata(symbol):
    """Return deterministic exchange-info evidence for Paper OPEN tests."""
    return {
        "status": "success",
        "symbol": symbol,
        "timestamp_ms": int(time.time() * 1000),
        "data": [{
            "source": "binance_live_exchange_info_verified",
            "symbol": symbol,
            "quoteAsset": "USDT",
            "status": "TRADING",
            "contractType": "PERPETUAL",
            "underlyingType": "COIN",
            "verified_at_ms": int(time.time() * 1000),
        }],
    }


def make_service(
    monkeypatch,
    price_source=None,
    order_book_source=None,
    market_event_filter=None,
    spot_price_source=None,
    cross_source_price_guard=None,
    account_key=None,
    contract_metadata_source=None,
):
    provider = BinanceKlineProvider()
    klines = make_trending_klines()

    monkeypatch.setattr(
        provider,
        "fetch_and_cache",
        lambda **kwargs: {
            "status": "success",
            "symbol": kwargs["symbol"],
            "interval": kwargs["interval"],
            "count": len(klines),
            "data": klines,
        },
    )

    # Every helper-created service gets an isolated SQLite database unless
    # the test explicitly supplied PAPER_ORDER_DB_PATH.  Sharing the default
    # persistent database leaks account versions, positions and pending orders
    # across tests, making outcomes depend on test order and prior runs.
    test_database_directory = None
    if "PAPER_ORDER_DB_PATH" not in os.environ:
        test_database_directory = tempfile.TemporaryDirectory(
            prefix="paper-trading-service-test-",
        )
        monkeypatch.setenv(
            "PAPER_ORDER_DB_PATH",
            os.path.join(test_database_directory.name, "paper-orders.sqlite3"),
        )

    trader = PaperTrader(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
    )
    engine = TradingEngine(
        paper_trader=trader,
        min_risk_reward_ratio=0.1,
        min_altcoin_risk_reward_ratio=0.1,
    )
    current_price = klines[-1]["close"]

    service = PaperTradingService(
        kline_provider=provider,
        trading_engine=engine,
        price_source=price_source or (
            lambda symbol: {
                "status": "success",
                "symbol": symbol,
                "price": current_price,
                "timestamp": int(time.time() * 1000),
            }
        ),
        order_book_source=order_book_source or (
            lambda symbol: make_order_book(
                symbol,
                current_price,
            )
        ),
        spot_price_source=spot_price_source,
        cross_source_price_guard=cross_source_price_guard,
        market_event_filter=market_event_filter,
        account_key=account_key,
        contract_metadata_source=contract_metadata_source or (
            lambda symbol: {
                "status": "success",
                "symbol": symbol,
                "timestamp_ms": int(time.time() * 1000),
                "data": [{
                    "source": "binance_live_exchange_info_verified",
                    "symbol": symbol,
                    "quoteAsset": "USDT",
                    "status": "TRADING",
                    "contractType": "PERPETUAL",
                    "underlyingType": "COIN",
                    "verified_at_ms": int(time.time() * 1000),
                }],
            }
        ),
    )

    # Keep the TemporaryDirectory alive for the lifetime of this service.
    service._test_database_directory = test_database_directory
    return service, trader


def test_service_analyzes_without_executing_or_fetching_order_book(monkeypatch):
    calls = []
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: calls.append("price"),
        order_book_source=lambda symbol: calls.append("book"),
    )

    result = service.evaluate_symbol(
        "BTCUSDT",
        execute=False,
    )

    assert result["status"] == "success"
    assert result["decision"] == "LONG"
    assert calls == []
    assert trader.position is None


def test_service_runs_full_binance_to_paper_execution_pipeline(monkeypatch):
    service, trader = make_service(monkeypatch)

    result = service.evaluate_symbol(
        "BTCUSDT",
        interval="5m",
        limit=100,
        execute=True,
    )

    assert result["status"] == "executed"
    assert trader.position is not None
    assert trader.position.symbol == "BTCUSDT"
    orders = service.order_state_store.list_orders()
    assert len(orders) == 1
    intent = service.order_state_store.get_order_intent(
        service.account_key, orders[0].order_id,
    )
    assert intent["intent_type"] == "OPEN"
    assert intent["payload"]["intent_schema_version"] == 2
    assert intent["payload"]["notional_quote_asset"] == "USDT"
    assert intent["payload"]["notional_reference_price_kind"] == "arrival_mid"
    assert intent["payload"]["notional_calculation_version"] == 1
    assert intent["payload"]["target_notional_quote"] == str(
        __import__("decimal").Decimal(str(intent["payload"]["quantity"]))
        * __import__("decimal").Decimal(str(intent["payload"]["arrival_mid_price"]))
    )
    assert intent["payload"]["stop_loss"] == trader.position.stop_loss
    assert intent["payload"]["take_profit"] == trader.position.take_profit
    assert intent["payload"]["is_altcoin"] is False


def test_service_stops_when_historical_klines_fail(monkeypatch):
    provider = BinanceKlineProvider()
    monkeypatch.setattr(
        provider,
        "fetch_and_cache",
        lambda **kwargs: {
            "status": "error",
            "message": "K线接口失败",
            "data": [],
        },
    )

    calls = []
    service = PaperTradingService(
        kline_provider=provider,
        price_source=lambda symbol: calls.append("price"),
        order_book_source=lambda symbol: calls.append("book"),
    )

    result = service.evaluate_symbol(
        "BTCUSDT",
        execute=True,
    )

    assert result["status"] == "error"
    assert result["stage"] == "klines"
    assert calls == []


def test_service_stops_when_ticker_fails(monkeypatch):
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: {
            "status": "error",
            "message": "ticker unavailable",
        },
    )

    result = service.evaluate_symbol(
        "BTCUSDT",
        execute=True,
    )

    assert result["status"] == "rejected"
    assert result["stage"] == "ticker"
    assert trader.position is None


def test_service_stops_when_order_book_fails(monkeypatch):
    service, trader = make_service(
        monkeypatch,
        order_book_source=lambda symbol: {
            "status": "error",
            "message": "depth unavailable",
        },
    )

    result = service.evaluate_symbol(
        "BTCUSDT",
        execute=True,
    )

    assert result["status"] == "rejected"
    assert result["stage"] == "order_book"
    assert trader.position is None


def test_service_rejects_non_boolean_execute_flag(monkeypatch):
    service, trader = make_service(monkeypatch)

    result = service.evaluate_symbol(
        "BTCUSDT",
        execute=1,
    )

    assert result["status"] == "rejected"
    assert trader.position is None


def test_service_update_price_uses_engine_freshness_checks(monkeypatch):
    service, trader = make_service(monkeypatch)
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    result = service.update_price(
        "BTCUSDT",
        90,
        timestamp=time.time() - 60,
    )

    assert result["status"] == "rejected"
    assert trader.position is not None


def test_service_blocks_large_btc_price_jump_before_order_book(monkeypatch):
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: {
            "status": "success",
            "symbol": symbol,
            "price": make_trending_klines()[-1]["close"] * 1.06,
            "timestamp": int(time.time() * 1000),
        },
    )

    result = service.evaluate_symbol(
        "BTCUSDT",
        execute=True,
    )

    assert result["status"] == "rejected"
    assert result["stage"] == "anomaly"
    assert "异常跳变" in result["reason"]
    assert trader.position is None


def test_service_uses_stricter_altcoin_price_jump_threshold(monkeypatch):
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: {
            "status": "success",
            "symbol": symbol,
            "price": make_trending_klines()[-1]["close"] * 1.04,
            "timestamp": int(time.time() * 1000),
        },
    )

    result = service.evaluate_symbol(
        "DOGEUSDT",
        is_altcoin=True,
        execute=True,
    )

    assert result["status"] == "rejected"
    assert result["stage"] == "anomaly"
    assert trader.position is None


def test_service_rejects_ticker_for_different_symbol(monkeypatch):
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: {
            "status": "success",
            "symbol": "ETHUSDT",
            "price": 100,
            "timestamp": int(time.time() * 1000),
        },
    )

    result = service.evaluate_symbol(
        "BTCUSDT",
        execute=True,
    )

    assert result["status"] == "rejected"
    assert "交易对不一致" in result["reason"]
    assert trader.position is None


def test_service_rejects_invalid_symbol_before_fetch(monkeypatch):
    provider = BinanceKlineProvider()
    calls = []
    monkeypatch.setattr(
        provider,
        "fetch_and_cache",
        lambda **kwargs: calls.append(kwargs),
    )
    service = PaperTradingService(kline_provider=provider)

    result = service.evaluate_symbol(None)

    assert result["status"] == "rejected"
    assert calls == []


def test_service_requires_stricter_altcoin_anomaly_threshold():
    import pytest

    with pytest.raises(ValueError, match="山寨币"):
        PaperTradingService(
            max_price_jump_pct=0.05,
            max_altcoin_price_jump_pct=0.06,
        )


def test_service_fails_closed_on_malformed_kline_provider_result(monkeypatch):
    provider = BinanceKlineProvider()
    monkeypatch.setattr(
        provider,
        "fetch_and_cache",
        lambda **kwargs: None,
    )
    service = PaperTradingService(kline_provider=provider)

    result = service.evaluate_symbol("BTCUSDT")

    assert result["status"] == "error"
    assert result["stage"] == "klines"


def test_websocket_anomaly_candidate_does_not_close_position(monkeypatch):
    service, trader = make_service(monkeypatch)
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
        take_profit=110,
    )

    result = service.handle_websocket_price({
        "symbol": "btcusdt",
        "price": 90,
        "timestamp": int(time.time() * 1000),
        "status": "anomaly",
        "price_anomaly": True,
    })

    assert result["status"] == "rejected"
    assert trader.position is not None
    assert trader.history == []


def test_websocket_normal_tick_triggers_take_profit(monkeypatch):
    service, trader = make_service(monkeypatch)
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
        take_profit=110,
    )

    result = service.handle_websocket_price({
        "symbol": "btcusdt",
        "price": 111,
        "timestamp": int(time.time() * 1000),
        "status": "success",
        "price_anomaly": False,
    })

    assert result["status"] == "closed"
    assert result["trade"]["reason"] == "take_profit"
    assert trader.position is None


def test_service_creates_websocket_with_price_callback(monkeypatch):
    service, _ = make_service(monkeypatch)

    client = service.create_websocket(
        ["BTCUSDT"],
        anomaly_threshold_pct=0.03,
    )

    assert client.symbols == ["btcusdt"]
    assert client.on_price == service.handle_websocket_price
    assert client.on_gap == service.handle_market_data_gap
    assert client.anomaly_threshold_pct == 0.03


def test_websocket_anomaly_confirmed_by_rest_can_trigger_stop(monkeypatch):
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: {
            "status": "success",
            "symbol": symbol,
            "price": 90.5,
            "timestamp": int(time.time() * 1000),
        },
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
        take_profit=110,
    )

    result = service.handle_websocket_price({
        "symbol": "btcusdt",
        "price": 90,
        "timestamp": int(time.time() * 1000),
        "status": "anomaly",
        "price_anomaly": True,
    })

    assert result["status"] == "closed"
    assert result["trade"]["reason"] == "stop_loss"
    assert trader.position is None


def test_service_does_not_fetch_entry_quotes_when_position_is_open(monkeypatch):
    calls = []
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: calls.append("price"),
        order_book_source=lambda symbol: calls.append("book"),
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
        take_profit=110,
    )

    result = service.evaluate_symbol(
        "ETHUSDT",
        execute=True,
    )

    assert result["status"] == "rejected"
    assert "已有持仓" in result["reason"]
    assert calls == []



def test_websocket_anomaly_rejects_stale_event_before_rest_confirmation(
    monkeypatch,
):
    calls = []
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: calls.append(symbol),
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    result = service.handle_websocket_price({
        "symbol": "BTCUSDT",
        "price": 90,
        "timestamp": int(time.time() * 1000) - 60_000,
        "status": "anomaly",
        "price_anomaly": True,
    })

    assert result["status"] == "rejected"
    assert "过期" in result["reason"]
    assert calls == []
    assert trader.position is not None


def test_websocket_anomaly_rejects_older_rest_confirmation(monkeypatch):
    event_timestamp = int(time.time() * 1000)
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: {
            "status": "success",
            "symbol": symbol,
            "price": 90,
            "timestamp": event_timestamp - 1000,
        },
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    result = service.handle_websocket_price({
        "symbol": "BTCUSDT",
        "price": 90,
        "timestamp": event_timestamp,
        "status": "anomaly",
        "price_anomaly": True,
    })

    assert result["status"] == "rejected"
    assert "早于" in result["reason"]
    assert trader.position is not None


def test_service_returns_rejection_when_ticker_source_raises(monkeypatch):
    def broken_source(symbol):
        raise RuntimeError("ticker source failed")

    service, trader = make_service(
        monkeypatch,
        price_source=broken_source,
    )

    result = service.evaluate_symbol("BTCUSDT", execute=True)

    assert result["status"] == "rejected"
    assert result["stage"] == "ticker"
    assert "ticker source failed" in result["reason"]
    assert trader.position is None


def test_service_returns_rejection_when_order_book_source_raises(monkeypatch):
    def broken_source(symbol):
        raise RuntimeError("order book source failed")

    service, trader = make_service(
        monkeypatch,
        order_book_source=broken_source,
    )

    result = service.evaluate_symbol("BTCUSDT", execute=True)

    assert result["status"] == "rejected"
    assert result["stage"] == "order_book"
    assert "order book source failed" in result["reason"]
    assert trader.position is None



def test_service_returns_error_for_invalid_kline_interval():
    service = PaperTradingService()

    result = service.evaluate_symbol(
        "BTCUSDT",
        interval="10m",
        execute=True,
    )

    assert result["status"] == "error"
    assert result["stage"] == "klines"
    assert "周期" in result["reason"]


def test_service_returns_error_when_kline_provider_raises(monkeypatch):
    provider = BinanceKlineProvider()

    def broken_provider(**kwargs):
        raise RuntimeError("kline provider failed")

    monkeypatch.setattr(
        provider,
        "fetch_and_cache",
        broken_provider,
    )
    service = PaperTradingService(kline_provider=provider)

    result = service.evaluate_symbol("BTCUSDT", execute=True)

    assert result["status"] == "error"
    assert result["stage"] == "klines"
    assert "kline provider failed" in result["reason"]



def test_service_holds_when_strategy_analysis_raises(monkeypatch):
    service, trader = make_service(monkeypatch)

    def broken_analysis(**kwargs):
        raise RuntimeError("strategy analysis failed")

    monkeypatch.setattr(
        service.trading_engine,
        "analyze",
        broken_analysis,
    )

    result = service.evaluate_symbol("BTCUSDT", execute=True)

    assert result["status"] == "hold"
    assert result["decision"] == "HOLD"
    assert result["stage"] == "analysis"
    assert "strategy analysis failed" in result["reasons"][0]
    assert trader.position is None



def test_service_persists_successful_paper_execution_as_filled_order(monkeypatch, tmp_path):
    service, trader = make_service(monkeypatch)
    service.order_state_store = PaperOrderStateStore(tmp_path / "orders.sqlite3")

    result = service.evaluate_symbol("BTCUSDT", execute=True)

    assert result["status"] == "executed"
    order_id = result["order_id"]
    order = service.order_state_store.get_order(order_id)
    assert order.status == "FILLED"
    assert order.filled_quantity == trader.position.quantity
    assert order.average_fill_price == trader.position.entry_price
    assert [event["to_status"] for event in service.order_state_store.list_events(order_id)] == [
        "SUBMITTED", "FILLED"
    ]


def test_service_records_paper_execution_rejection_without_open_position(monkeypatch, tmp_path):
    service, trader = make_service(monkeypatch)
    service.order_state_store = PaperOrderStateStore(tmp_path / "orders.sqlite3")

    def reject_open(**kwargs):
        raise ValueError("paper risk limit rejected")

    monkeypatch.setattr(trader, "open_position", reject_open)
    result = service.evaluate_symbol("BTCUSDT", execute=True)

    assert result["status"] == "rejected"
    order = service.order_state_store.get_order(result["order_id"])
    assert order.status == "REJECTED"
    assert "risk limit" in order.rejection_reason
    assert trader.position is None


def test_service_fails_closed_when_order_fill_persistence_fails(monkeypatch, tmp_path):
    service, trader = make_service(monkeypatch)
    store = PaperOrderStateStore(tmp_path / "orders.sqlite3")
    service.order_state_store = store
    original_apply = store.apply_event

    def fail_filled(order_id, **kwargs):
        if kwargs.get("status") == "FILLED":
            raise OSError("simulated sqlite write failure")
        return original_apply(order_id, **kwargs)

    monkeypatch.setattr(store, "apply_event", fail_filled)
    result = service.evaluate_symbol("BTCUSDT", execute=True)

    assert result["status"] == "reconciliation_required"
    assert result["account_position_open"] is True
    order = original_apply.__self__.get_order(result["order_id"])
    assert order.status == "SUBMITTED"
    assert store.get_recovery_status(result["order_id"])["recovery_action"] == "reconcile_before_action"



def test_reconciliation_report_flags_matching_position_without_auto_replay(monkeypatch, tmp_path):
    service, trader = make_service(monkeypatch)
    store = PaperOrderStateStore(tmp_path / "orders.sqlite3")
    service.order_state_store = store
    original_apply = store.apply_event

    def fail_filled(order_id, **kwargs):
        if kwargs.get("status") == "FILLED":
            raise OSError("sqlite unavailable")
        return original_apply(order_id, **kwargs)

    monkeypatch.setattr(store, "apply_event", fail_filled)
    result = service.evaluate_symbol("BTCUSDT", execute=True)
    report = service.get_order_reconciliation_report()

    assert result["status"] == "reconciliation_required"
    assert report["read_only"] is True
    assert report["unresolved_count"] == 1
    item = report["items"][0]
    assert item["order_id"] == result["order_id"]
    assert item["account_position_matches_order"] is True
    assert item["recovery_action"] == "manual_reconciliation_required"
    assert item["automatic_replay_allowed"] is False
    assert store.get_order(result["order_id"]).status == "SUBMITTED"
    assert trader.position is not None


def test_reconciliation_report_keeps_unmatched_submitted_order_unresolved(monkeypatch, tmp_path):
    service, trader = make_service(monkeypatch)
    store = PaperOrderStateStore(tmp_path / "orders.sqlite3")
    service.order_state_store = store
    store.register_order("orphan", "ETHUSDT", "BUY", 0.1, created_at=time.time())
    store.apply_event("orphan", event_id="orphan-submit", status="SUBMITTED")

    report = service.get_order_reconciliation_report()

    assert report["unresolved_count"] == 1
    assert report["items"][0]["account_position_matches_order"] is False
    assert report["items"][0]["automatic_replay_allowed"] is False
    assert report["items"][0]["intent_status"] == "missing"
    assert trader.position is None



def test_service_uses_shared_sqlite_transaction_for_open_order_and_account(monkeypatch, tmp_path):
    provider = BinanceKlineProvider()
    klines = make_trending_klines()
    monkeypatch.setattr(
        provider, "fetch_and_cache",
        lambda **kwargs: {
            "status": "success", "symbol": kwargs["symbol"],
            "interval": kwargs["interval"], "count": len(klines), "data": klines,
        },
    )
    store = PaperOrderStateStore(tmp_path / "shared.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="service-paper",
    )
    engine = TradingEngine(
        paper_trader=trader,
        min_risk_reward_ratio=0.1,
        min_altcoin_risk_reward_ratio=0.1,
    )
    price = klines[-1]["close"]
    service = PaperTradingService(
        kline_provider=provider,
        trading_engine=engine,
        order_state_store=store,
        account_key="service-paper",
        price_source=lambda symbol: {
            "status": "success", "symbol": symbol, "price": price,
            "timestamp": int(time.time() * 1000),
        },
        order_book_source=lambda symbol: make_order_book(symbol, price),
        contract_metadata_source=make_verified_contract_metadata,
    )

    result = service.evaluate_symbol("BTCUSDT", execute=True)

    assert result["status"] == "executed"
    order = store.get_order(result["order_id"])
    account = store.load_account_snapshot("service-paper")
    assert order.status == "FILLED"
    assert account["state"]["position"]["symbol"] == "BTCUSDT"
    assert account["state"]["balance"] == trader.balance



def test_service_atomic_open_failure_keeps_order_submitted_and_account_flat(monkeypatch, tmp_path):
    provider = BinanceKlineProvider()
    klines = make_trending_klines()
    monkeypatch.setattr(
        provider, "fetch_and_cache",
        lambda **kwargs: {
            "status": "success", "symbol": kwargs["symbol"],
            "interval": kwargs["interval"], "count": len(klines), "data": klines,
        },
    )
    store = PaperOrderStateStore(tmp_path / "shared-failure.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="service-failure",
    )
    engine = TradingEngine(
        paper_trader=trader,
        min_risk_reward_ratio=0.1,
        min_altcoin_risk_reward_ratio=0.1,
    )
    price = klines[-1]["close"]
    service = PaperTradingService(
        kline_provider=provider,
        trading_engine=engine,
        order_state_store=store,
        account_key="service-failure",
        price_source=lambda symbol: {
            "status": "success", "symbol": symbol, "price": price,
            "timestamp": int(time.time() * 1000),
        },
        order_book_source=lambda symbol: make_order_book(symbol, price),
        contract_metadata_source=make_verified_contract_metadata,
    )
    original_commit = store.commit_account_fill

    def fail_commit(*args, **kwargs):
        raise OSError("simulated transaction failure")

    monkeypatch.setattr(store, "commit_account_fill", fail_commit)
    result = service.evaluate_symbol("BTCUSDT", execute=True)
    monkeypatch.setattr(store, "commit_account_fill", original_commit)

    assert result["status"] == "reconciliation_required"
    assert trader.position is None
    assert trader.balance == 200
    order = store.get_order(result["order_id"])
    assert order.status == "SUBMITTED"
    assert store.load_account_snapshot("service-failure")["state"]["position"] is None
    assert store.get_recovery_status(result["order_id"])["automatic_resubmit_allowed"] is False



def test_default_service_shares_sqlite_store_and_restores_account_after_restart(tmp_path):
    database = tmp_path / "default-paper.sqlite3"
    store = PaperOrderStateStore(database)

    first_service = PaperTradingService(
        order_state_store=store,
        account_key="restart-test",
    )
    first_trader = first_service.trading_engine.paper_trader

    assert first_trader.state_store is first_service.order_state_store
    assert first_trader.account_key == "restart-test"
    assert first_trader.balance == 200.0

    first_trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100.0,
        stop_loss=95.0,
    )
    saved_balance = first_trader.balance

    restarted_service = PaperTradingService(
        order_state_store=PaperOrderStateStore(database),
        account_key="restart-test",
    )
    restored_trader = restarted_service.trading_engine.paper_trader

    assert restored_trader.state_store is restarted_service.order_state_store
    assert restored_trader.position is not None
    assert restored_trader.position.symbol == "BTCUSDT"
    assert restored_trader.position.quantity == 0.1
    assert restored_trader.balance == saved_balance



def test_default_service_stop_loss_atomically_fills_close_order(tmp_path):
    store = PaperOrderStateStore(tmp_path / "close-stop.sqlite3")
    service = PaperTradingService(order_state_store=store, account_key="close-stop")
    trader = service.trading_engine.paper_trader
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    result = service.update_price(
        "BTCUSDT",
        94,
        int(time.time() * 1000),
    )

    assert result["status"] == "closed"
    order = store.get_order(result["order_id"])
    assert order.status == "FILLED"
    assert order.side == "SELL"
    assert order.filled_quantity == 0.1
    assert order.average_fill_price == result["trade"]["exit_price"]
    assert trader.position is None
    assert store.load_account_snapshot("close-stop")["state"]["position"] is None
    assert [event["to_status"] for event in store.list_events(order.order_id)] == [
        "SUBMITTED", "FILLED"
    ]


def test_default_service_manual_close_atomically_fills_close_order(tmp_path):
    store = PaperOrderStateStore(tmp_path / "close-manual.sqlite3")
    service = PaperTradingService(order_state_store=store, account_key="close-manual")
    trader = service.trading_engine.paper_trader
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    result = service.close_position(102, reason="manual")

    assert result["status"] == "closed"
    assert result["trade"]["reason"] == "manual"
    order = store.get_order(result["order_id"])
    assert order.status == "FILLED"
    assert order.side == "SELL"
    assert order.average_fill_price == result["trade"]["exit_price"]
    assert trader.position is None


def test_default_service_close_failure_keeps_position_and_submitted_order(tmp_path, monkeypatch):
    store = PaperOrderStateStore(tmp_path / "close-failure.sqlite3")
    service = PaperTradingService(order_state_store=store, account_key="close-failure")
    trader = service.trading_engine.paper_trader
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )
    original_commit = store.commit_account_fill

    def fail_close(*args, **kwargs):
        raise OSError("simulated close transaction failure")

    monkeypatch.setattr(store, "commit_account_fill", fail_close)
    result = service.update_price("BTCUSDT", 94, int(time.time() * 1000))

    assert result["status"] == "reconciliation_required"
    assert result["account_position_open"] is True
    assert trader.position is not None
    order = store.get_order(result["order_id"])
    assert order.status == "SUBMITTED"
    snapshot = store.load_account_snapshot("close-failure")
    assert snapshot["state"]["position"] is not None
    assert snapshot["state"]["position"]["close_order_id"] == result["order_id"]
    assert trader.position.close_order_id == result["order_id"]
    assert store.get_recovery_status(result["order_id"])["recovery_action"] == "reconcile_before_action"

    # 模拟进程重启：从同一SQLite恢复后，报告必须仍能把活动订单关联到原持仓。
    restarted = PaperTradingService(
        order_state_store=PaperOrderStateStore(tmp_path / "close-failure.sqlite3"),
        account_key="close-failure",
    )
    report = restarted.get_order_reconciliation_report()
    assert report["unresolved_count"] == 1
    item = report["items"][0]
    assert item["order_id"] == result["order_id"]
    assert item["intent_status"] == "valid"
    assert item["intent_type"] == "CLOSE"
    assert item["account_position_matches_order"] is True
    assert item["position_identity_matches"] is True
    assert item["position_fill_quantity_matches"] is True
    assert item["automatic_replay_allowed"] is False
    assert item["recovery_action"] == "manual_reconciliation_required"
    assert callable(original_commit)



def test_default_service_invalid_manual_close_does_not_register_order(tmp_path, monkeypatch):
    store = PaperOrderStateStore(tmp_path / "close-invalid.sqlite3")
    service = PaperTradingService(order_state_store=store, account_key="close-invalid")
    trader = service.trading_engine.paper_trader
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )
    calls = []
    original_register = store.register_order

    def record_register(**kwargs):
        calls.append(kwargs)
        return original_register(**kwargs)

    monkeypatch.setattr(store, "register_order", record_register)
    result = service.close_position(float("nan"), reason="manual")

    assert result["status"] == "rejected"
    assert calls == []
    assert trader.position is not None


def make_store_backed_service(tmp_path):
    store = PaperOrderStateStore(tmp_path / "paper-service-partial.sqlite3")
    trader = PaperTrader(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        state_store=store,
        account_key="partial-service-test",
    )
    engine = TradingEngine(paper_trader=trader)
    service = PaperTradingService(
        trading_engine=engine,
        order_state_store=store,
        account_key="partial-service-test",
    )
    return service, trader, store


def test_account_control_audit_events_are_immutable(tmp_path):
    import sqlite3

    service, trader, store = make_store_backed_service(tmp_path)
    service.pause_new_entries("immutable audit")
    event = store.list_account_control_events("partial-service-test")[0]

    with store._connect() as db:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute(
                "UPDATE paper_account_control_events SET reason='tampered' WHERE event_id=?",
                (event["event_id"],),
            )
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute(
                "DELETE FROM paper_account_control_events WHERE event_id=?",
                (event["event_id"],),
            )
    assert store.list_account_control_events("partial-service-test")[0]["reason"] == "immutable audit"


def test_pause_and_resume_write_account_scoped_append_only_audit_events(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    service.pause_new_entries("audit pause")
    service.resume_new_entries()

    events = store.list_account_control_events("partial-service-test")
    assert [event["version"] for event in events] == [2, 1]
    assert events[0]["from_paused"] is True
    assert events[0]["to_paused"] is False
    assert events[0]["actor"] == "service"
    assert events[1]["from_paused"] is False
    assert events[1]["to_paused"] is True
    assert events[1]["reason"] == "audit pause"
    assert store.list_account_control_events("another-account") == []


def test_persistent_entry_pause_blocks_new_open_but_allows_close(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    paused = service.pause_new_entries("risk operator pause")
    assert paused["status"] == "paused"
    assert paused["control"]["paused"] is True

    blocked = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=90,
    )
    assert blocked["status"] == "rejected"
    assert "暂停新开仓" in blocked["reason"]
    assert store.list_orders(account_key="partial-service-test") == []

    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    close_order = service.register_partial_close_order(0.1)
    assert close_order["status"] == "submitted"


def test_paused_account_keeps_market_analysis_but_never_enters_or_fetches_execution_data(
    tmp_path, monkeypatch,
):
    service, trader, store = make_store_backed_service(tmp_path)
    service.pause_new_entries("operator emergency pause")
    analysis_calls = []
    execution_calls = []

    monkeypatch.setattr(
        service.kline_provider,
        "fetch_and_cache",
        lambda **kwargs: {"status": "success", "data": make_trending_klines()},
    )
    monkeypatch.setattr(
        service.trading_engine,
        "analyze",
        lambda **kwargs: analysis_calls.append(kwargs) or {
            "status": "success",
            "symbol": kwargs["symbol"],
            "decision": "LONG",
            "reasons": ["analysis only"],
        },
    )
    service.price_source = lambda symbol: execution_calls.append("price")
    service.order_book_source = lambda symbol: execution_calls.append("order_book")

    result = service.evaluate_symbol("BTCUSDT", execute=True)

    assert result["status"] == "success"
    assert result["decision"] == "LONG"
    assert result["execution_blocked"] is True
    assert result["execution_block_stage"] == "account_pause"
    assert result["execution_block_reason"] == "operator emergency pause"
    assert len(analysis_calls) == 1
    assert execution_calls == []
    assert trader.position is None
    assert store.list_orders(account_key="partial-service-test") == []


def test_paused_account_marks_analysis_failure_as_observe_only(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    service.pause_new_entries("analysis should continue")
    monkeypatch.setattr(
        service.kline_provider,
        "fetch_and_cache",
        lambda **kwargs: {"status": "success", "data": make_trending_klines()},
    )

    def fail_analysis(**kwargs):
        raise RuntimeError("strategy unavailable")

    monkeypatch.setattr(service.trading_engine, "analyze", fail_analysis)
    result = service.evaluate_symbol("BTCUSDT", execute=True)

    assert result["status"] == "hold"
    assert result["decision"] == "HOLD"
    assert result["execution_blocked"] is True
    assert result["execution_block_reason"] == "analysis should continue"
    assert result["execution_block_stage"] == "account_pause"
    assert trader.position is None
    assert store.list_orders(account_key="partial-service-test") == []


def test_resume_new_entries_clears_persistent_pause_and_cas_version(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    service.pause_new_entries("test pause")
    resumed = service.resume_new_entries()
    assert resumed["status"] == "active"
    assert resumed["control"]["paused"] is False
    assert resumed["control"]["reason"] is None

    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=90,
    )
    assert registered["status"] == "submitted"


def test_pause_reports_existing_open_orders_without_auto_cancelling(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=90,
    )
    paused = service.pause_new_entries("operator pause")
    assert registered["order_id"] in paused["active_open_order_ids"]
    assert store.get_order_for_account("partial-service-test", registered["order_id"]).status == "SUBMITTED"


def test_partial_open_registration_rejects_stale_worker_after_account_becomes_occupied(tmp_path):
    store = PaperOrderStateStore(tmp_path / "partial-open-registration-cas.sqlite3")
    stale = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="partial-open-cas",
    )
    stale_service = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=stale),
        order_state_store=store,
        account_key="partial-open-cas",
    )
    primary = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="partial-open-cas",
    )
    primary.open_position("BTCUSDT", "long", 0.1, 100, 90)
    before = store.load_account_snapshot("partial-open-cas")

    result = stale_service.register_partial_open_order(
        "ETHUSDT", "long", 0.02, stop_loss=90,
    )

    assert result["status"] == "reconciliation_required"
    order_id = result["order_id"]
    assert store.get_order(order_id) is None
    assert store.get_order_intent("partial-open-cas", order_id) is None
    assert store.load_account_snapshot("partial-open-cas") == before
    assert stale.position is None


def test_service_registers_and_applies_partial_open_fills_atomically(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order("BTCUSDT", "long", 0.02, stop_loss=95)
    assert registered["status"] == "submitted"

    first = service.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=registered["version"],
        event_id="partial-open-fill-1",
        stop_loss=95,
    )
    assert first["status"] == "partially_filled"
    assert first["remaining_quantity"] == 0.01
    assert trader.position.quantity == 0.01
    assert store.get_order(registered["order_id"]).filled_quantity == 0.01

    second = service.apply_open_fill(
        registered["order_id"], 0.01, 98,
        expected_order_version=first["order"].version,
        event_id="partial-open-fill-2",
        stop_loss=95,
    )
    assert second["status"] == "filled"
    assert second["remaining_quantity"] == 0
    assert trader.position.quantity == 0.02
    assert math.isclose(trader.position.entry_price, 99)
    assert store.get_order(registered["order_id"]).status == "FILLED"


def test_service_partial_open_cancel_keeps_filled_position_and_rejects_late_fill(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order("BTCUSDT", "long", 0.02, stop_loss=95)
    first = service.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=registered["version"],
        event_id="partial-open-cancel-fill",
        stop_loss=95,
    )
    pending = service.request_order_cancel(
        registered["order_id"],
        event_id="partial-open-cancel-request",
        expected_order_version=first["order"].version,
    )
    assert pending["status"] == "cancel_pending"
    cancelled = service.confirm_order_cancel(
        registered["order_id"],
        event_id="partial-open-cancel-confirm",
        expected_order_version=pending["version"],
    )
    assert cancelled["status"] == "cancelled"
    assert cancelled["filled_quantity"] == 0.01
    assert cancelled["remaining_quantity"] == 0.01
    assert trader.position.quantity == 0.01
    late = service.apply_open_fill(
        registered["order_id"], 0.005, 100,
        expected_order_version=cancelled["version"],
        event_id="partial-open-after-cancel",
        stop_loss=95,
    )
    assert late["status"] == "rejected"
    assert trader.position.quantity == 0.01


def test_service_partial_open_duplicate_fill_is_reported_without_double_accounting(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order("BTCUSDT", "long", 0.02, stop_loss=95)
    first = service.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=registered["version"],
        event_id="partial-open-duplicate",
        stop_loss=95,
    )
    before_balance = trader.balance
    replay = service.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=first["order"].version,
        event_id="partial-open-duplicate",
        stop_loss=95,
    )
    assert replay["status"] == "duplicate"
    assert trader.balance == before_balance
    assert trader.position.quantity == 0.01



def test_atomic_close_registration_cas_conflict_leaves_no_order_or_binding(tmp_path):
    store = PaperOrderStateStore(tmp_path / "atomic-close-registration-cas.sqlite3")
    primary = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="atomic-close-cas",
    )
    primary.open_position("BTCUSDT", "long", 0.1, 100, 90)
    stale = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="atomic-close-cas",
    )
    stale_service = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=stale),
        order_state_store=store,
        account_key="atomic-close-cas",
    )
    primary._persist_state(balance=primary.balance - 1)
    before = store.load_account_snapshot("atomic-close-cas")

    result = stale_service.register_partial_close_order(0.05)

    assert result["status"] == "reconciliation_required"
    order_id = result["order_id"]
    assert store.get_order(order_id) is None
    assert store.get_order_intent("atomic-close-cas", order_id) is None
    after = store.load_account_snapshot("atomic-close-cas")
    assert after == before
    assert after["state"]["position"]["close_order_id"] is None
    assert stale.position.close_order_id is None


def test_service_registers_and_applies_partial_close_fills(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    registered = service.register_partial_close_order(0.1)
    assert registered["status"] == "submitted", registered
    first = service.apply_close_fill(
        registered["order_id"], 0.04, 110,
        expected_order_version=registered["version"],
        event_id="service-close-fill-1",
    )
    assert first["status"] == "partially_closed"
    assert math.isclose(trader.position.quantity, 0.06)
    assert first["order"].status == "PARTIALLY_FILLED"
    second = service.apply_close_fill(
        registered["order_id"], 0.06, 112,
        expected_order_version=first["order"].version,
        event_id="service-close-fill-2",
    )
    assert second["status"] == "closed"
    assert trader.position is None
    assert len(trader.history) == 1
    assert store.get_order(registered["order_id"]).status == "FILLED"


def test_service_blocks_overlapping_close_orders_and_supports_next_after_filled_partial_order(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    first = service.register_partial_close_order(0.04)
    assert first["status"] == "submitted"
    blocked = service.register_partial_close_order(0.02)
    assert blocked["status"] == "rejected"
    fill = service.apply_close_fill(
        first["order_id"], 0.04, 110,
        expected_order_version=first["version"],
        event_id="service-close-first-complete",
    )
    assert fill["status"] == "partially_closed"
    assert fill["order"].status == "FILLED"
    assert trader.position.close_order_id is None
    second = service.register_partial_close_order(0.06)
    assert second["status"] == "submitted"


def test_service_partial_close_duplicate_event_does_not_double_realize(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    registered = service.register_partial_close_order(0.1)
    first = service.apply_close_fill(
        registered["order_id"], 0.04, 110,
        expected_order_version=registered["version"],
        event_id="service-close-duplicate",
    )
    before = (trader.balance, trader.position.quantity, trader.position.realized_gross_pnl)
    duplicate = service.apply_close_fill(
        registered["order_id"], 0.04, 110,
        expected_order_version=first["order"].version,
        event_id="service-close-duplicate",
    )
    assert duplicate["status"] == "duplicate"
    assert (trader.balance, trader.position.quantity, trader.position.realized_gross_pnl) == before




def test_partial_open_fill_uses_durable_intent_and_rejects_parameter_override(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95, take_profit=110,
        is_altcoin=False,
    )
    assert registered["status"] == "submitted"
    intent = store.get_order_intent("partial-service-test", registered["order_id"])
    assert intent["payload"]["stop_loss"] == 95
    assert intent["payload"]["take_profit"] == 110

    rejected = service.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=registered["version"],
        event_id="intent-override-rejected", stop_loss=90,
    )
    assert rejected["status"] == "rejected"
    assert trader.position is None

    applied = service.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=registered["version"],
        event_id="intent-persisted-fill",
    )
    assert applied["status"] == "partially_filled"
    assert trader.position.stop_loss == 95
    assert trader.position.take_profit == 110


def test_partial_open_fill_missing_intent_fails_closed(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    order = store.register_order("legacy-no-intent", "BTCUSDT", "BUY", 0.01)
    submitted = store.apply_event(
        order.order_id, event_id="legacy-no-intent-submit",
        status="SUBMITTED", expected_version=order.version,
    )
    result = service.apply_open_fill(
        order.order_id, 0.01, 100,
        expected_order_version=submitted.version,
        event_id="legacy-no-intent-fill", stop_loss=95,
    )
    assert result["status"] == "reconciliation_required"
    assert trader.position is None
    assert store.get_order(order.order_id).status == "SUBMITTED"


def test_partial_close_order_persists_exact_position_identity_and_reason(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position(
        symbol="BTCUSDT", side="long", quantity=0.02,
        entry_price=100, stop_loss=95,
    )
    position_id = trader.position.position_id
    registered = service.register_partial_close_order(0.01, reason="risk_reduce")
    assert registered["status"] == "submitted"
    intent = store.get_order_intent("partial-service-test", registered["order_id"])
    assert intent["payload"]["position_identity"] == position_id
    assert intent["payload"]["reason"] == "risk_reduce"

    result = service.apply_close_fill(
        registered["order_id"], 0.01, 102,
        expected_order_version=registered["version"],
        event_id="close-intent-fill",
    )
    assert result["status"] == "partially_closed"
    assert trader.position.position_id == position_id


def test_close_fill_fails_closed_when_position_identity_does_not_match_intent(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position(
        symbol="BTCUSDT", side="long", quantity=0.02,
        entry_price=100, stop_loss=95,
    )
    registered = service.register_partial_close_order(0.01)
    original = trader.position
    trader.position = type(original)(**{**original.__dict__, "position_id": "different-position"})
    result = service.apply_close_fill(
        registered["order_id"], 0.01, 102,
        expected_order_version=registered["version"],
        event_id="wrong-position-close-fill",
    )
    assert result["status"] == "reconciliation_required"
    assert trader.position.quantity == original.quantity


def test_confirm_partial_close_cancel_unbinds_order_and_keeps_remaining_position(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position(
        symbol="BTCUSDT", side="long", quantity=0.02,
        entry_price=100, stop_loss=95,
    )
    registered = service.register_partial_close_order(0.02)
    pending = service.request_order_cancel(
        registered["order_id"], event_id="close-cancel-request",
        expected_order_version=registered["version"],
    )
    cancelled = service.confirm_order_cancel(
        registered["order_id"], event_id="close-cancel-confirm",
        expected_order_version=pending["version"],
    )
    assert cancelled["status"] == "cancelled"
    assert trader.position.close_order_id is None
    assert trader.position.quantity == 0.02


def test_close_cancel_confirmation_atomically_persists_unbound_position(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position(
        symbol="BTCUSDT", side="long", quantity=0.02,
        entry_price=100, stop_loss=95,
    )
    registered = service.register_partial_close_order(0.02)
    pending = service.request_order_cancel(
        registered["order_id"], event_id="atomic-close-cancel-request",
        expected_order_version=registered["version"],
    )
    before = store.load_account_snapshot("partial-service-test")
    result = service.confirm_order_cancel(
        registered["order_id"], event_id="atomic-close-cancel-confirm",
        expected_order_version=pending["version"],
    )
    after = store.load_account_snapshot("partial-service-test")
    assert result["status"] == "cancelled"
    assert after["version"] == before["version"] + 1
    assert after["state"]["position"]["close_order_id"] is None
    assert store.get_order(registered["order_id"]).status == "CANCELLED"
    assert trader.position.close_order_id is None


def test_close_cancel_confirmation_rejects_wrong_position_identity(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position(
        symbol="BTCUSDT", side="long", quantity=0.02,
        entry_price=100, stop_loss=95,
    )
    registered = service.register_partial_close_order(0.02)
    pending = service.request_order_cancel(
        registered["order_id"], event_id="wrong-position-cancel-request",
        expected_order_version=registered["version"],
    )
    original = trader.position
    trader.position = type(original)(**{
        **original.__dict__, "position_id": "not-the-bound-position",
    })
    before_order = store.get_order(registered["order_id"])
    result = service.confirm_order_cancel(
        registered["order_id"], event_id="wrong-position-cancel-confirm",
        expected_order_version=pending["version"],
    )
    assert result["status"] == "reconciliation_required"
    assert store.get_order(registered["order_id"]).status == "CANCEL_PENDING"
    assert store.get_order(registered["order_id"]).version == before_order.version


def test_reconciliation_report_validates_open_intent_against_persisted_position(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )
    filled = service.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=registered["version"],
        event_id="recovery-report-open-fill",
    )
    assert filled["status"] == "partially_filled"

    report = service.get_order_reconciliation_report()
    assert report["read_only"] is True
    assert report["unresolved_count"] == 1
    item = report["items"][0]
    assert item["intent_status"] == "valid"
    assert item["intent_type"] == "OPEN"
    assert item["account_position_matches_order"] is True
    assert item["position_identity_matches"] is True
    assert item["automatic_replay_allowed"] is False


def test_reconciliation_report_marks_corrupt_intent_without_mutating_ledger(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )
    before = store.get_order(registered["order_id"])
    with store._connect() as db:
        db.execute(
            "UPDATE paper_order_intents SET payload_json=? WHERE order_id=?",
            ('{"intent_type":"OPEN","symbol":"BTCUSDT"}', registered["order_id"]),
        )
    report = service.get_order_reconciliation_report()
    assert report["items"][0]["intent_status"] == "corrupt"
    assert store.get_order(registered["order_id"]) == before
    assert trader.position is None


def test_account_lease_acquisition_retries_only_within_configured_startup_window(
    tmp_path, monkeypatch,
):
    import backend.trading.paper_trading_service as service_module

    store = PaperOrderStateStore(tmp_path / "lease-retry.sqlite3")
    attempts = []

    acquire_real_lease = store.acquire_account_lease

    def acquire_with_one_transient_conflict(*args, **kwargs):
        attempts.append((args, kwargs))
        if len(attempts) == 1:
            return False
        return acquire_real_lease(*args, **kwargs)

    monkeypatch.setattr(store, "acquire_account_lease", acquire_with_one_transient_conflict)
    monkeypatch.setattr(service_module.time, "sleep", lambda _seconds: None)

    service = PaperTradingService(
        order_state_store=store,
        account_key="lease-retry",
        require_account_lease=True,
        account_lease_acquire_timeout_seconds=5,
    )

    assert service._account_lease_acquired is True
    assert len(attempts) == 2
    assert service.close() is True


def test_service_account_lease_blocks_second_writer_until_owner_releases(tmp_path):
    store = PaperOrderStateStore(tmp_path / "lease-service.sqlite3")
    first = PaperTradingService(
        order_state_store=store, account_key="lease-paper",
        require_account_lease=True,
    )
    second = PaperTradingService(
        order_state_store=store, account_key="lease-paper",
        require_account_lease=True,
    )
    assert first._account_lease_acquired is True
    assert second._account_lease_acquired is False
    market_update = second.update_price(
        "BTCUSDT", 100, int(time.time() * 1000),
    )
    assert market_update["status"] == "reconciliation_required"
    market_health = second.get_market_data_health()
    assert market_health["received_count"] == 1
    assert market_health["accepted_count"] == 1
    blocked = second.register_partial_open_order(
        "BTCUSDT", "long", 0.01, stop_loss=95,
    )
    assert blocked["status"] == "reconciliation_required"
    assert first.close() is True

    third = PaperTradingService(
        order_state_store=store, account_key="lease-paper",
        require_account_lease=True,
    )
    assert third._account_lease_acquired is True
    assert third.close() is True


def test_idempotent_replay_refreshes_stale_worker_before_next_fill(tmp_path):
    store = PaperOrderStateStore(tmp_path / "stale-worker.sqlite3")
    trader_a = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="stale-worker",
    )
    service_a = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=trader_a),
        order_state_store=store, account_key="stale-worker",
    )
    # 第二个实例在首次成交前加载旧快照，模拟另一个worker的陈旧内存。
    trader_b = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="stale-worker",
    )
    service_b = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=trader_b),
        order_state_store=store, account_key="stale-worker",
    )
    registered = service_a.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )
    stale_version = trader_b._state_version
    first = service_a.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=registered["version"],
        event_id="stale-worker-first-fill",
    )
    assert first["status"] == "partially_filled"
    assert trader_a._state_version == stale_version + 1
    assert trader_b._state_version == stale_version

    replay = service_b.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=first["order"].version,
        event_id="stale-worker-first-fill",
    )
    assert replay["status"] == "duplicate"
    # 幂等重放应同步持久化账户状态与版本，允许worker继续处理下一笔有效增量成交。
    assert trader_b._state_version == trader_a._state_version
    assert trader_b.position is not None
    assert trader_b.position.quantity == pytest.approx(0.01)

    next_fill = service_b.apply_open_fill(
        registered["order_id"], 0.01, 98,
        expected_order_version=first["order"].version,
        event_id="stale-worker-second-fill",
    )
    assert next_fill["status"] == "filled"
    assert store.get_order(registered["order_id"]).filled_quantity == 0.02
    snapshot = store.load_account_snapshot("stale-worker")
    assert snapshot["state"]["position"]["quantity"] == 0.02


def test_stale_service_can_refresh_only_after_all_orders_are_terminal(tmp_path):
    store = PaperOrderStateStore(tmp_path / "refresh-stale.sqlite3")
    trader_a = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="refresh-stale",
    )
    service_a = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=trader_a),
        order_state_store=store, account_key="refresh-stale",
    )
    trader_b = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="refresh-stale",
    )
    service_b = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=trader_b),
        order_state_store=store, account_key="refresh-stale",
    )
    registered = service_a.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )
    first = service_a.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=registered["version"],
        event_id="refresh-stale-fill",
    )
    blocked = service_b.refresh_account_from_store()
    assert blocked["status"] == "reconciliation_required"
    assert blocked["active_order_ids"] == [registered["order_id"]]
    assert trader_b.position is None

    pending = service_a.request_order_cancel(
        registered["order_id"], event_id="refresh-stale-cancel-request",
        expected_order_version=first["order"].version,
    )
    cancelled = service_a.confirm_order_cancel(
        registered["order_id"], event_id="refresh-stale-cancel-confirm",
        expected_order_version=pending["version"],
    )
    assert cancelled["status"] == "cancelled"

    refreshed = service_b.refresh_account_from_store()
    assert refreshed["status"] == "refreshed"
    assert trader_b.position.quantity == 0.01
    assert trader_b.balance == trader_a.balance
    assert trader_b._state_version == trader_a._state_version


def test_service_lease_owner_is_enforced_by_sqlite_atomic_account_commit(tmp_path):
    store = PaperOrderStateStore(tmp_path / "service-lease-fence.sqlite3")
    service = PaperTradingService(
        order_state_store=store, account_key="service-lease-fence",
        require_account_lease=True, account_lease_ttl_seconds=60,
    )
    trader = service.trading_engine.paper_trader
    assert trader.account_lease_owner_id == service.account_lease_owner_id
    assert store.acquire_account_lease(
        "service-lease-fence", "replacement-worker",
        ttl_seconds=60, now=time.time() + 120,
    )
    with pytest.raises(RuntimeError, match="owner不匹配"):
        trader._persist_state(balance=trader.balance - 1)
    assert trader.position is None
    assert store.load_account_snapshot("service-lease-fence")["state"]["balance"] == 200


def test_full_execution_is_blocked_when_recovery_finds_active_order(monkeypatch):
    calls = []
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: calls.append("ticker"),
        order_book_source=lambda symbol: calls.append("order_book"),
        account_key=f"cross-source-{time.time_ns()}",
    )
    service.order_state_store.register_order_with_intent(
        "startup-active-order", "BTCUSDT", "BUY", 0.01,
        account_key=service.account_key,
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.01, "stop_loss": 95, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
    )
    result = service.evaluate_symbol("BTCUSDT", execute=True)
    assert result["status"] == "reconciliation_required"
    assert result["active_order_ids"] == ["startup-active-order"]
    assert calls == []
    assert trader.position is None


def test_direct_paper_trader_snapshot_write_cannot_bypass_active_order_guard(tmp_path):
    store = PaperOrderStateStore(tmp_path / "direct-active-order-guard.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="direct-active-guard",
    )
    store.register_order_with_intent(
        "direct-active-order", "BTCUSDT", "BUY", 0.01,
        account_key="direct-active-guard",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.01, "stop_loss": 95, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
    )
    with pytest.raises(RuntimeError, match="未终结订单"):
        trader.open_position(
            symbol="ETHUSDT", side="long", quantity=0.01,
            entry_price=100, stop_loss=95,
        )
    assert trader.position is None
    snapshot = store.load_account_snapshot("direct-active-guard")
    assert snapshot["state"]["position"] is None


def test_reconciliation_report_detects_close_fill_quantity_drift(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    opened = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )
    open_fill = service.apply_open_fill(
        opened["order_id"], 0.02, 100,
        expected_order_version=opened["version"],
        event_id="recovery-close-audit-open",
    )
    assert open_fill["status"] == "filled"

    closing = service.register_partial_close_order(quantity=0.02, reason="manual")
    close_fill = service.apply_close_fill(
        closing["order_id"], 0.01, 101,
        expected_order_version=closing["version"],
        event_id="recovery-close-audit-fill",
    )
    assert close_fill["status"] == "partially_closed"
    assert trader.position.close_order_filled_quantity == 0.01

    # 模拟快照字段损坏：订单账本仍记录0.01，但账户快照错误地记录0。
    corrupted = type(trader.position)(**{
        **trader.position.__dict__,
        "close_order_filled_quantity": 0.0,
    })
    trader._persist_state(position=corrupted)
    trader.position = corrupted

    report = service.get_order_reconciliation_report()
    item = report["items"][0]
    assert item["intent_status"] == "valid"
    assert item["position_identity_matches"] is True
    assert item["position_fill_quantity_matches"] is False
    assert item["account_position_matches_order"] is False
    assert item["automatic_replay_allowed"] is False


def test_account_lease_heartbeat_renews_while_service_is_idle(tmp_path, monkeypatch):
    store = PaperOrderStateStore(tmp_path / "lease-heartbeat.sqlite3")
    renew_called = __import__("threading").Event()
    original_renew = store.renew_account_lease

    def observed_renew(account_key, owner_id, *, ttl_seconds):
        result = original_renew(
            account_key, owner_id, ttl_seconds=ttl_seconds,
        )
        renew_called.set()
        return result

    monkeypatch.setattr(store, "renew_account_lease", observed_renew)
    service = PaperTradingService(
        order_state_store=store,
        account_key="lease-heartbeat",
        require_account_lease=True,
        account_lease_ttl_seconds=5,
    )
    try:
        initial = store.get_account_lease("lease-heartbeat")
        assert renew_called.wait(timeout=3)
        renewed = store.get_account_lease("lease-heartbeat")
        assert renewed["owner_id"] == service.account_lease_owner_id
        assert renewed["lease_until"] > initial["lease_until"]
        assert service._account_lease_acquired is True
    finally:
        assert service.close() is True
        assert service._lease_heartbeat_thread is None or not service._lease_heartbeat_thread.is_alive()


def test_account_lease_heartbeat_failure_fences_service(tmp_path, monkeypatch):
    store = PaperOrderStateStore(tmp_path / "lease-heartbeat-failure.sqlite3")
    renew_called = __import__("threading").Event()

    def failed_renew(account_key, owner_id, *, ttl_seconds):
        renew_called.set()
        return False

    monkeypatch.setattr(store, "renew_account_lease", failed_renew)
    service = PaperTradingService(
        order_state_store=store,
        account_key="lease-heartbeat-failure",
        require_account_lease=True,
        account_lease_ttl_seconds=5,
    )
    assert renew_called.wait(timeout=3)
    assert service._account_lease_acquired is False
    blocked = service.register_partial_open_order(
        "BTCUSDT", "long", 0.01, stop_loss=95,
    )
    assert blocked["status"] == "reconciliation_required"
    assert blocked["reason"]
    trader = service.trading_engine.paper_trader
    assert service.close() is True
    assert store.get_account_lease("lease-heartbeat-failure") is None
    # close后不能清空旧owner标识，否则直接调用PaperTrader会绕过租约fencing。
    with pytest.raises(RuntimeError, match="账户租约不存在"):
        trader._persist_state(balance=trader.balance - 1)


def test_account_lease_guard_fails_closed_on_storage_error(tmp_path, monkeypatch):
    import sqlite3

    store = PaperOrderStateStore(tmp_path / "lease-storage-error.sqlite3")
    service = PaperTradingService(
        order_state_store=store,
        account_key="lease-storage-error",
        require_account_lease=True,
        account_lease_ttl_seconds=60,
    )

    def broken_renew(*args, **kwargs):
        raise sqlite3.OperationalError("database is temporarily unavailable")

    monkeypatch.setattr(store, "renew_account_lease", broken_renew)
    blocked = service.register_partial_open_order(
        "BTCUSDT", "long", 0.01, stop_loss=95,
    )
    assert blocked["status"] == "reconciliation_required"
    assert "租约续租失败" in blocked["reason"]
    assert service._account_lease_acquired is False
    assert service.close() is True
    assert store.get_account_lease("lease-storage-error") is None


def test_default_service_take_profit_atomically_fills_close_order_and_persists_intent(tmp_path):
    store = PaperOrderStateStore(tmp_path / "close-take-profit.sqlite3")
    service = PaperTradingService(order_state_store=store, account_key="close-take-profit")
    trader = service.trading_engine.paper_trader
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
        take_profit=105,
    )

    result = service.update_price(
        "BTCUSDT",
        106,
        int(time.time() * 1000),
    )

    assert result["status"] == "closed"
    assert result["trade"]["reason"] == "take_profit"
    order = store.get_order(result["order_id"])
    assert order.status == "FILLED"
    assert order.side == "SELL"
    assert order.filled_quantity == 0.1
    assert order.average_fill_price == result["trade"]["exit_price"]
    intent = store.get_order_intent("close-take-profit", result["order_id"])
    assert intent["intent_type"] == "CLOSE"
    assert intent["payload"]["reason"] == "take_profit"
    assert intent["payload"]["position_identity"]
    assert trader.position is None
    snapshot = store.load_account_snapshot("close-take-profit")
    assert snapshot["state"]["position"] is None
    assert [event["to_status"] for event in store.list_events(order.order_id)] == [
        "SUBMITTED", "FILLED"
    ]


@pytest.mark.parametrize(
    "reason,market_price",
    [
        ("stop_loss", 106),
        ("take_profit", 89),
    ],
)
def test_default_service_short_exit_atomically_fills_buy_order(tmp_path, reason, market_price):
    account_key = f"short-close-{reason}"
    store = PaperOrderStateStore(tmp_path / f"{account_key}.sqlite3")
    trader = PaperTrader(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        allow_short=True,
        state_store=store,
        account_key=account_key,
    )
    engine = TradingEngine(paper_trader=trader)
    service = PaperTradingService(
        trading_engine=engine,
        order_state_store=store,
        account_key=account_key,
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="short",
        quantity=0.1,
        entry_price=100,
        stop_loss=105,
        take_profit=90,
        short_approved=True,
    )

    result = service.update_price(
        "BTCUSDT",
        market_price,
        int(time.time() * 1000),
    )

    assert result["status"] == "closed"
    assert result["trade"]["reason"] == reason
    order = store.get_order(result["order_id"])
    assert order.status == "FILLED"
    assert order.side == "BUY"
    assert order.filled_quantity == 0.1
    assert order.average_fill_price == result["trade"]["exit_price"]
    intent = store.get_order_intent(account_key, result["order_id"])
    assert intent["intent_type"] == "CLOSE"
    assert intent["payload"]["side"] == "short"
    assert intent["payload"]["reason"] == reason
    assert trader.position is None
    assert store.load_account_snapshot(account_key)["state"]["position"] is None
    assert [event["to_status"] for event in store.list_events(order.order_id)] == [
        "SUBMITTED", "FILLED"
    ]


def test_close_waits_for_inflight_heartbeat_before_releasing_lease(tmp_path, monkeypatch):
    store = PaperOrderStateStore(tmp_path / "lease-close-race.sqlite3")
    heartbeat_entered = threading.Event()
    allow_heartbeat_to_finish = threading.Event()
    release_observed = threading.Event()
    original_renew = store.renew_account_lease
    original_release = store.release_account_lease

    def blocked_renew(account_key, owner_id, *, ttl_seconds):
        heartbeat_entered.set()
        assert allow_heartbeat_to_finish.wait(timeout=5)
        return original_renew(
            account_key, owner_id, ttl_seconds=ttl_seconds,
        )

    def observed_release(account_key, owner_id):
        release_observed.set()
        return original_release(account_key, owner_id)

    monkeypatch.setattr(store, "renew_account_lease", blocked_renew)
    monkeypatch.setattr(store, "release_account_lease", observed_release)
    service = PaperTradingService(
        order_state_store=store,
        account_key="lease-close-race",
        require_account_lease=True,
        account_lease_ttl_seconds=5,
    )
    close_result = []
    close_thread = None
    try:
        assert heartbeat_entered.wait(timeout=3)
        # 将关闭等待上限压到旧实现的最短值；旧实现会在1秒后错误释放，
        # 新实现必须等待续租真正结束，不能靠一个短暂的等待窗口误通过。
        service.account_lease_ttl_seconds = 0.01
        close_thread = threading.Thread(target=lambda: close_result.append(service.close()))
        close_thread.start()
        assert not release_observed.wait(timeout=1.2)
        assert close_thread.is_alive()
        allow_heartbeat_to_finish.set()
        close_thread.join(timeout=3)
        assert not close_thread.is_alive()
        assert close_result == [True]
        assert release_observed.is_set()
        assert store.get_account_lease("lease-close-race") is None
    finally:
        allow_heartbeat_to_finish.set()
        if close_thread is not None:
            close_thread.join(timeout=3)
        if service._account_lease_acquired:
            service.close()


def test_duplicate_cancel_confirmation_restores_stale_worker_account_snapshot(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    registered = service.register_partial_close_order(0.1)
    requested = service.request_order_cancel(
        registered["order_id"],
        event_id="stale-cancel-request",
        expected_order_version=registered["version"],
    )
    assert requested["status"] == "cancel_pending"

    stale_trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="partial-service-test",
    )
    stale_service = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=stale_trader),
        order_state_store=store,
        account_key="partial-service-test",
    )
    confirmed = service.confirm_order_cancel(
        registered["order_id"],
        event_id="stale-cancel-confirm",
        expected_order_version=requested["version"],
    )
    assert confirmed["status"] == "cancelled"
    assert trader.position.close_order_id is None

    replay = stale_service.confirm_order_cancel(
        registered["order_id"],
        event_id="stale-cancel-confirm",
        expected_order_version=requested["version"],
    )

    assert replay["status"] == "duplicate"
    assert replay["idempotent_replay"] is True
    assert stale_trader.position is not None
    assert stale_trader.position.close_order_id is None
    assert stale_trader.position.position_id == trader.position.position_id
    snapshot = store.load_account_snapshot("partial-service-test")
    assert stale_trader._state_version == snapshot["version"]


def test_partial_close_cancel_preserves_fill_replay_and_rejects_new_late_fill(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position(
        symbol="BTCUSDT", side="long", quantity=0.1,
        entry_price=100, stop_loss=95,
    )
    registered = service.register_partial_close_order(0.05)
    first = service.apply_close_fill(
        registered["order_id"], 0.02, 110,
        expected_order_version=registered["version"],
        event_id="close-cancel-replay-fill",
    )
    assert first["status"] == "partially_closed"
    assert first["order"].status == "PARTIALLY_FILLED"

    pending = service.request_order_cancel(
        registered["order_id"],
        event_id="close-cancel-replay-request",
        expected_order_version=first["order"].version,
    )
    assert pending["status"] == "cancel_pending"

    # 撤单请求发出后、确认返回前仍可能收到真实成交回报；模拟账本必须接收
    # 这笔迟到但有效的增量成交，并在撤单确认时保留它。
    during_cancel = service.apply_close_fill(
        registered["order_id"], 0.01, 111,
        expected_order_version=pending["version"],
        event_id="close-cancel-race-fill",
    )
    assert during_cancel["status"] == "partially_closed"
    assert during_cancel["order"].status == "CANCEL_PENDING"
    before_cancel_confirmation = (
        trader.balance,
        trader.position.quantity,
        trader.position.realized_gross_pnl,
        trader.position.realized_exit_fee,
    )

    cancelled = service.confirm_order_cancel(
        registered["order_id"],
        event_id="close-cancel-replay-confirm",
        expected_order_version=during_cancel["order"].version,
    )
    assert cancelled["status"] == "cancelled"
    assert cancelled["filled_quantity"] == pytest.approx(0.03)
    assert cancelled["remaining_quantity"] == pytest.approx(0.02)
    assert trader.position.close_order_id is None
    assert (
        trader.balance,
        trader.position.quantity,
        trader.position.realized_gross_pnl,
        trader.position.realized_exit_fee,
    ) == before_cancel_confirmation

    before = before_cancel_confirmation
    replay = service.apply_close_fill(
        registered["order_id"], 0.01, 111,
        expected_order_version=cancelled["version"],
        event_id="close-cancel-race-fill",
    )
    assert replay["status"] == "duplicate"
    assert (
        trader.balance,
        trader.position.quantity,
        trader.position.realized_gross_pnl,
        trader.position.realized_exit_fee,
    ) == before

    late = service.apply_close_fill(
        registered["order_id"], 0.01, 111,
        expected_order_version=cancelled["version"],
        event_id="close-cancel-new-late-fill",
    )
    assert late["status"] == "rejected"
    assert store.get_order(registered["order_id"]).status == "CANCELLED"
    assert (
        trader.balance,
        trader.position.quantity,
        trader.position.realized_gross_pnl,
        trader.position.realized_exit_fee,
    ) == before

    next_order = service.register_partial_close_order(0.07)
    assert next_order["status"] == "submitted"


def test_service_cannot_cancel_another_accounts_order(tmp_path):
    store = PaperOrderStateStore(tmp_path / "cross-account-cancel.sqlite3")
    owner = PaperTradingService(order_state_store=store, account_key="owner-account")
    other = PaperTradingService(order_state_store=store, account_key="other-account")
    registered = owner.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )
    pending = owner.request_order_cancel(
        registered["order_id"],
        event_id="owner-account-cancel-request",
        expected_order_version=registered["version"],
    )
    assert pending["status"] == "cancel_pending"
    other_snapshot_before = store.load_account_snapshot("other-account")
    assert other_snapshot_before is not None

    blocked = other.confirm_order_cancel(
        registered["order_id"],
        event_id="other-account-cancel-confirm",
        expected_order_version=pending["version"],
    )
    assert blocked["status"] == "reconciliation_required"
    assert "不存在或不属于当前账户" in blocked["reason"]
    assert "跨账户" not in blocked["reason"]
    assert store.get_order(registered["order_id"]).status == "CANCEL_PENDING"
    assert store.load_account_snapshot("other-account") == other_snapshot_before


def test_expired_service_heartbeat_cannot_revive_or_release_replacement_owner(tmp_path, monkeypatch):
    store = PaperOrderStateStore(tmp_path / "lease-replacement-owner.sqlite3")
    renew_called = threading.Event()
    original_renew = store.renew_account_lease

    def observed_renew(account_key, owner_id, *, ttl_seconds):
        result = original_renew(
            account_key, owner_id, ttl_seconds=ttl_seconds,
        )
        renew_called.set()
        return result

    monkeypatch.setattr(store, "renew_account_lease", observed_renew)
    service = PaperTradingService(
        order_state_store=store,
        account_key="lease-replacement-owner",
        require_account_lease=True,
        account_lease_ttl_seconds=5,
    )
    replacement_owner = "replacement-worker"
    try:
        assert service._account_lease_acquired is True
        # 使用未来时间模拟原租约过期后另一个worker成功接管。
        assert store.acquire_account_lease(
            "lease-replacement-owner",
            replacement_owner,
            ttl_seconds=60,
            now=time.time() + 120,
        )
        assert renew_called.wait(timeout=3)
        assert service._account_lease_acquired is False
        current = store.get_account_lease("lease-replacement-owner")
        assert current["owner_id"] == replacement_owner

        # 旧服务close只能按旧owner释放；不能删除或续活新owner的租约。
        assert service.close() is False
        current = store.get_account_lease("lease-replacement-owner")
        assert current["owner_id"] == replacement_owner
        trader = service.trading_engine.paper_trader
        with pytest.raises(RuntimeError, match="owner不匹配"):
            trader._persist_state(balance=trader.balance - 1)
    finally:
        service.close()
        assert store.release_account_lease(
            "lease-replacement-owner", replacement_owner,
        ) is True


def test_close_order_binding_failure_keeps_submitted_order_for_reconciliation(tmp_path, monkeypatch):
    store = PaperOrderStateStore(tmp_path / "close-bind-failure.sqlite3")
    service = PaperTradingService(order_state_store=store, account_key="close-bind-failure")
    trader = service.trading_engine.paper_trader
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )
    original_persist = trader._persist_state

    def fail_after_atomic_binding(*args, **kwargs):
        result = original_persist(*args, **kwargs)
        if kwargs.get("paper_order_registration") is not None:
            raise RuntimeError("simulated worker failure after atomic close registration")
        return result

    monkeypatch.setattr(trader, "_persist_state", fail_after_atomic_binding)
    result = service.update_price("BTCUSDT", 94, int(time.time() * 1000))

    assert result["status"] == "reconciliation_required"
    assert result["order_id"]
    order = store.get_order(result["order_id"])
    assert order.status == "SUBMITTED"
    assert trader.position is not None
    assert trader.position.close_order_id is None
    assert store.load_account_snapshot("close-bind-failure")["state"]["position"]["close_order_id"] == result["order_id"]
    intent = store.get_order_intent("close-bind-failure", result["order_id"])
    assert intent["intent_type"] == "CLOSE"
    assert intent["payload"]["position_identity"] == trader.position.position_id
    assert store.get_recovery_status(result["order_id"])["recovery_action"] == "reconcile_before_action"
    report = service.get_order_reconciliation_report()
    assert report["unresolved_count"] == 1
    item = report["items"][0]
    assert item["intent_status"] == "valid"
    assert item["position_identity_matches"] is True
    assert item["account_position_matches_order"] is True
    assert item["automatic_replay_allowed"] is False


@pytest.mark.parametrize("action", ["manual_close", "stop_loss"])
def test_service_fails_closed_when_close_order_is_already_active(tmp_path, action):
    store = PaperOrderStateStore(tmp_path / f"active-close-{action}.sqlite3")
    service = PaperTradingService(order_state_store=store, account_key=f"active-close-{action}")
    trader = service.trading_engine.paper_trader
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )
    existing = service.register_partial_close_order(0.02, reason="risk_reduce")
    assert existing["status"] == "submitted"

    if action == "manual_close":
        result = service.close_position(101, reason="manual")
    else:
        result = service.update_price("BTCUSDT", 94, int(time.time() * 1000))

    assert result["status"] == "reconciliation_required"
    assert existing["order_id"] in result["blocking_order_ids"]
    active = store.list_orders(active_only=True, account_key=f"active-close-{action}")
    assert [item.order_id for item in active] == [existing["order_id"]]
    assert store.get_order(existing["order_id"]).status == "SUBMITTED"
    assert trader.position is not None
    assert trader.position.close_order_id == existing["order_id"]
    assert math.isclose(trader.position.quantity, 0.1)


def test_reconciliation_report_audits_order_event_chain_without_mutating_state(tmp_path):
    store = PaperOrderStateStore(tmp_path / "event-chain-audit.sqlite3")
    service = PaperTradingService(
        order_state_store=store,
        account_key="event-chain-audit",
    )
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )
    assert registered["status"] == "submitted"
    order_before = store.get_order(registered["order_id"])
    snapshot_before = store.load_account_snapshot("event-chain-audit")

    report = service.get_order_reconciliation_report()

    assert report["read_only"] is True
    assert report["unresolved_count"] == 1
    item = report["items"][0]
    assert item["order_id"] == registered["order_id"]
    assert item["event_history_count"] == order_before.version
    assert item["event_history_status"] == "valid"
    assert item["latest_event"]["to_status"] == order_before.status
    assert item["automatic_replay_allowed"] is False
    assert store.get_order(registered["order_id"]) == order_before
    assert store.load_account_snapshot("event-chain-audit") == snapshot_before


def test_reconciliation_report_does_not_fall_back_to_memory_when_snapshot_is_corrupt(tmp_path, monkeypatch):
    store = PaperOrderStateStore(tmp_path / "corrupt-snapshot-report.sqlite3")
    service = PaperTradingService(
        order_state_store=store,
        account_key="corrupt-snapshot-report",
    )
    trader = service.trading_engine.paper_trader
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    def corrupt_snapshot(_account_key):
        raise ValueError("simulated corrupt snapshot")

    monkeypatch.setattr(store, "load_account_snapshot", corrupt_snapshot)
    report = service.get_order_reconciliation_report()

    assert report["read_only"] is True
    assert report["account_snapshot_status"] == "corrupt"
    assert report["account_snapshot_error"] == "ValueError"
    assert report["position_status"] == "unknown"
    assert report["account_has_open_position"] is None


def test_reconciliation_report_flags_malformed_persisted_position(tmp_path, monkeypatch):
    store = PaperOrderStateStore(tmp_path / "malformed-position-report.sqlite3")
    service = PaperTradingService(
        order_state_store=store,
        account_key="malformed-position-report",
    )

    def malformed_snapshot(_account_key):
        return {
            "account_key": "malformed-position-report",
            "version": 1,
            "updated_at": 1,
            "state": {"position": {"quantity": "not-a-number"}},
        }

    monkeypatch.setattr(store, "load_account_snapshot", malformed_snapshot)
    report = service.get_order_reconciliation_report()

    assert report["account_snapshot_status"] == "valid"
    assert report["position_status"] == "corrupt"
    assert report["account_has_open_position"] is None


def test_reconciliation_report_marks_snapshot_storage_failure_unavailable(tmp_path, monkeypatch):
    store = PaperOrderStateStore(tmp_path / "unavailable-snapshot-report.sqlite3")
    service = PaperTradingService(
        order_state_store=store,
        account_key="unavailable-snapshot-report",
    )

    def unavailable_snapshot(_account_key):
        raise OSError("simulated storage read failure")

    monkeypatch.setattr(store, "load_account_snapshot", unavailable_snapshot)
    report = service.get_order_reconciliation_report()

    assert report["account_snapshot_status"] == "unavailable"
    assert report["account_snapshot_error"] == "OSError"
    assert report["position_status"] == "unknown"
    assert report["account_has_open_position"] is None

def test_reconciliation_report_excludes_other_accounts_active_orders(tmp_path):
    store = PaperOrderStateStore(tmp_path / "reconciliation-account-isolation.sqlite3")
    owner = PaperTradingService(order_state_store=store, account_key="owner-account")
    other = PaperTradingService(order_state_store=store, account_key="other-account")
    owner_order = owner.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )
    foreign_order = other.register_partial_open_order(
        "ETHUSDT", "long", 0.03, stop_loss=90,
    )

    report = owner.get_order_reconciliation_report()

    assert report["account_key"] == "owner-account"
    assert report["unresolved_count"] == 1
    assert [item["order_id"] for item in report["items"]] == [owner_order["order_id"]]
    assert foreign_order["order_id"] not in {
        item["order_id"] for item in report["items"]
    }


def test_reconciliation_report_surfaces_legacy_orphan_without_foreign_events(tmp_path):
    store = PaperOrderStateStore(tmp_path / "reconciliation-legacy-orphan.sqlite3")
    service = PaperTradingService(
        order_state_store=store,
        account_key="audit-account",
    )
    orphan = store.register_order(
        "legacy-orphan-order", "BTCUSDT", "BUY", 0.02, created_at=10,
    )
    store.apply_event(
        orphan.order_id, event_id="legacy-orphan-submit", status="SUBMITTED",
        expected_version=0, event_time=11,
    )

    report = service.get_order_reconciliation_report()

    assert report["unresolved_count"] == 1
    item = report["items"][0]
    assert item["order_id"] == orphan.order_id
    assert item["intent_status"] == "missing"
    assert item["event_history_count"] == 0
    assert item["event_history_status"] == "missing"
    assert item["latest_event"] is None
    assert item["automatic_replay_allowed"] is False
    assert store.list_events(orphan.order_id) == [{
        "event_id": "legacy-orphan-submit",
        "order_id": orphan.order_id,
        "from_status": "NEW",
        "to_status": "SUBMITTED",
        "created_at": 11.0,
    }]

def test_reconciliation_report_survives_order_event_history_storage_failure(tmp_path, monkeypatch):
    store = PaperOrderStateStore(tmp_path / "event-history-unavailable.sqlite3")
    service = PaperTradingService(
        order_state_store=store,
        account_key="event-history-unavailable",
    )
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )

    def unavailable_events(_account_key, _order_id):
        raise OSError("simulated event history read failure")

    monkeypatch.setattr(store, "list_events_for_account", unavailable_events)
    report = service.get_order_reconciliation_report()

    assert report["read_only"] is True
    assert report["unresolved_count"] == 1
    item = report["items"][0]
    assert item["order_id"] == registered["order_id"]
    assert item["event_history_status"] == "unavailable"
    assert item["event_history_error"] == "OSError"
    assert item["event_history_count"] == 0
    assert item["latest_event"] is None
    assert item["automatic_replay_allowed"] is False


def test_reconciliation_report_marks_intent_storage_failure_unavailable(tmp_path, monkeypatch):
    store = PaperOrderStateStore(tmp_path / "intent-unavailable.sqlite3")
    service = PaperTradingService(
        order_state_store=store,
        account_key="intent-unavailable",
    )
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )

    def unavailable_intent(_account_key, _order_id):
        raise OSError("simulated intent read failure")

    monkeypatch.setattr(store, "get_order_intent", unavailable_intent)
    report = service.get_order_reconciliation_report()

    assert report["read_only"] is True
    item = report["items"][0]
    assert item["order_id"] == registered["order_id"]
    assert item["intent_status"] == "unavailable"
    assert item["account_position_matches_order"] is None
    assert item["event_history_status"] == "valid"
    assert item["automatic_replay_allowed"] is False

def test_reconciliation_report_returns_unknown_when_order_ledger_is_unavailable(tmp_path, monkeypatch):
    store = PaperOrderStateStore(tmp_path / "order-ledger-unavailable.sqlite3")
    service = PaperTradingService(
        order_state_store=store,
        account_key="order-ledger-unavailable",
    )

    def unavailable_orders(*, active_only=False, limit=500, account_key=None):
        raise OSError("simulated order ledger read failure")

    monkeypatch.setattr(store, "list_orders", unavailable_orders)
    report = service.get_order_reconciliation_report()

    assert report["read_only"] is True
    assert report["order_store_status"] == "unavailable"
    assert report["order_store_error"] == "OSError"
    assert report["account_snapshot_status"] == "not_checked"
    assert report["position_status"] == "unknown"
    assert report["unresolved_count"] is None
    assert report["account_has_open_position"] is None
    assert report["items"] == []
    assert "人工核对" in report["warning"]

def test_open_fill_fails_closed_when_intent_storage_is_unavailable(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )

    def unavailable_intent(_account_key, _order_id):
        raise OSError("simulated intent database read failure")

    monkeypatch.setattr(store, "get_order_intent", unavailable_intent)
    result = service.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=registered["version"],
        event_id="open-fill-intent-unavailable",
    )

    assert result["status"] == "reconciliation_required"
    assert "OSError" in result["reason"]
    assert trader.position is None
    assert trader.balance == 200
    current = store.get_order(registered["order_id"])
    assert current.status == "SUBMITTED"
    assert current.filled_quantity == 0


def test_close_fill_fails_closed_when_intent_storage_is_unavailable(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    registered = service.register_partial_close_order(0.1)
    original_quantity = trader.position.quantity
    original_balance = trader.balance

    def unavailable_intent(_account_key, _order_id):
        raise OSError("simulated close intent database read failure")

    monkeypatch.setattr(store, "get_order_intent", unavailable_intent)
    result = service.apply_close_fill(
        registered["order_id"], 0.04, 110,
        expected_order_version=registered["version"],
        event_id="close-fill-intent-unavailable",
    )

    assert result["status"] == "reconciliation_required"
    assert "OSError" in result["reason"]
    assert trader.position.quantity == original_quantity
    assert trader.balance == original_balance
    current = store.get_order(registered["order_id"])
    assert current.status == "SUBMITTED"
    assert current.filled_quantity == 0

def test_open_fill_fails_closed_when_account_order_read_is_unavailable(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )

    def unavailable_order(_account_key, _order_id):
        raise OSError("simulated account order read failure")

    monkeypatch.setattr(store, "get_order_for_account", unavailable_order)
    result = service.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=registered["version"],
        event_id="open-fill-order-read-unavailable",
    )

    assert result["status"] == "reconciliation_required"
    assert "OSError" in result["reason"]
    assert trader.position is None
    assert trader.balance == 200


def test_close_fill_fails_closed_when_account_order_read_is_unavailable(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    registered = service.register_partial_close_order(0.1)
    original_quantity = trader.position.quantity
    original_balance = trader.balance

    def unavailable_order(_account_key, _order_id):
        raise OSError("simulated account order read failure")

    monkeypatch.setattr(store, "get_order_for_account", unavailable_order)
    result = service.apply_close_fill(
        registered["order_id"], 0.04, 110,
        expected_order_version=registered["version"],
        event_id="close-fill-order-read-unavailable",
    )

    assert result["status"] == "reconciliation_required"
    assert "OSError" in result["reason"]
    assert trader.position.quantity == original_quantity
    assert trader.balance == original_balance

def test_open_fill_fails_closed_when_idempotency_record_read_is_unavailable(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )

    def unavailable_replay(*_args, **_kwargs):
        raise OSError("simulated fill event replay read failure")

    monkeypatch.setattr(store, "get_fill_event_replay", unavailable_replay)
    result = service.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=registered["version"],
        event_id="open-fill-replay-read-unavailable",
    )

    assert result["status"] == "reconciliation_required"
    assert "OSError" in result["reason"]
    assert trader.position is None
    assert trader.balance == 200
    current = store.get_order(registered["order_id"])
    assert current.filled_quantity == 0
    assert current.status == "SUBMITTED"


def test_close_fill_fails_closed_when_idempotency_record_read_is_unavailable(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    registered = service.register_partial_close_order(0.1)
    original_quantity = trader.position.quantity
    original_balance = trader.balance

    def unavailable_replay(*_args, **_kwargs):
        raise OSError("simulated close fill event replay read failure")

    monkeypatch.setattr(store, "get_fill_event_replay", unavailable_replay)
    result = service.apply_close_fill(
        registered["order_id"], 0.04, 110,
        expected_order_version=registered["version"],
        event_id="close-fill-replay-read-unavailable",
    )

    assert result["status"] == "reconciliation_required"
    assert "OSError" in result["reason"]
    assert trader.position.quantity == original_quantity
    assert trader.balance == original_balance
    current = store.get_order(registered["order_id"])
    assert current.filled_quantity == 0
    assert current.status == "SUBMITTED"

def test_open_fill_requires_reconciliation_when_replay_ledger_is_inconsistent(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )

    def inconsistent_replay(*_args, **_kwargs):
        raise RuntimeError("idempotency event has no matching account snapshot")

    monkeypatch.setattr(store, "get_fill_event_replay", inconsistent_replay)
    result = service.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=registered["version"],
        event_id="open-fill-replay-ledger-inconsistent",
    )

    assert result["status"] == "reconciliation_required"
    assert "账本不一致" in result["reason"]
    assert trader.position is None
    assert trader.balance == 200
    assert store.get_order(registered["order_id"]).filled_quantity == 0


def test_close_fill_requires_reconciliation_when_replay_ledger_is_inconsistent(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    registered = service.register_partial_close_order(0.1)
    original_quantity = trader.position.quantity
    original_balance = trader.balance

    def inconsistent_replay(*_args, **_kwargs):
        raise RuntimeError("idempotency event has no matching account snapshot")

    monkeypatch.setattr(store, "get_fill_event_replay", inconsistent_replay)
    result = service.apply_close_fill(
        registered["order_id"], 0.04, 110,
        expected_order_version=registered["version"],
        event_id="close-fill-replay-ledger-inconsistent",
    )

    assert result["status"] == "reconciliation_required"
    assert "账本不一致" in result["reason"]
    assert trader.position.quantity == original_quantity
    assert trader.balance == original_balance
    assert store.get_order(registered["order_id"]).filled_quantity == 0



def test_duplicate_open_fill_refreshes_stale_worker_account_snapshot(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    stale_trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="partial-service-test",
    )
    stale_service = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=stale_trader),
        order_state_store=store,
        account_key="partial-service-test",
    )
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )

    first = service.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=registered["version"],
        event_id="duplicate-open-refresh-snapshot",
    )
    assert first["status"] == "partially_filled"
    assert stale_trader.position is None

    replay = stale_service.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=registered["version"],
        event_id="duplicate-open-refresh-snapshot",
    )

    assert replay["status"] == "duplicate"
    assert stale_trader.position is not None
    assert stale_trader.position.quantity == pytest.approx(0.01)
    assert stale_trader.balance == pytest.approx(trader.balance)
    assert stale_trader._state_version == replay["account_version"]


def test_duplicate_close_fill_refreshes_stale_worker_account_snapshot(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    stale_trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="partial-service-test",
    )
    stale_service = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=stale_trader),
        order_state_store=store,
        account_key="partial-service-test",
    )
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    registered = service.register_partial_close_order(0.1)

    first = service.apply_close_fill(
        registered["order_id"], 0.04, 110,
        expected_order_version=registered["version"],
        event_id="duplicate-close-refresh-snapshot",
    )
    assert first["status"] == "partially_closed"
    assert stale_trader.position is None

    replay = stale_service.apply_close_fill(
        registered["order_id"], 0.04, 110,
        expected_order_version=registered["version"],
        event_id="duplicate-close-refresh-snapshot",
    )

    assert replay["status"] == "duplicate"
    assert stale_trader.position is not None
    assert stale_trader.position.quantity == pytest.approx(0.06)
    assert stale_trader.balance == pytest.approx(trader.balance)
    assert stale_trader._state_version == replay["account_version"]


def test_full_paper_trader_order_commit_rejects_foreign_account_intent(tmp_path):
    store = PaperOrderStateStore(tmp_path / "full-cross-account-order.sqlite3")
    account_a = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="full-account-a",
    )
    account_b = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="full-account-b",
    )
    service_a = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=account_a),
        order_state_store=store, account_key="full-account-a",
    )
    registered = service_a.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=90,
    )
    before_a = store.load_account_snapshot("full-account-a")
    before_b = store.load_account_snapshot("full-account-b")

    with pytest.raises(RuntimeError, match="不属于当前模拟账户"):
        account_b.open_position(
            symbol="BTCUSDT", side="long", quantity=0.02,
            entry_price=100, stop_loss=90,
            paper_order_id=registered["order_id"],
            paper_order_version=registered["version"],
            paper_order_event_id="foreign-full-fill",
        )

    assert store.get_order_for_account("full-account-a", registered["order_id"]).status == "SUBMITTED"
    assert store.load_account_snapshot("full-account-a") == before_a
    assert store.load_account_snapshot("full-account-b") == before_b
    assert account_a.position is None
    assert account_b.position is None


def test_direct_partial_open_fill_cannot_read_or_modify_another_account_order(tmp_path):
    store = PaperOrderStateStore(tmp_path / "direct-cross-account-open.sqlite3")
    account_a = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="account-a",
    )
    account_b = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="account-b",
    )
    service_a = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=account_a),
        order_state_store=store, account_key="account-a",
    )
    registered = service_a.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=90,
    )
    before_a = store.load_account_snapshot("account-a")
    before_b = store.load_account_snapshot("account-b")

    with pytest.raises(KeyError, match="订单不存在"):
        account_b.apply_partial_open_fill(
            registered["order_id"], 0.01, 100,
            expected_order_version=registered["version"],
            event_id="cross-account-open-attempt",
            stop_loss=90,
        )

    assert store.get_order_for_account("account-a", registered["order_id"]).status == "SUBMITTED"
    assert store.load_account_snapshot("account-a") == before_a
    assert store.load_account_snapshot("account-b") == before_b
    assert account_a.position is None
    assert account_b.position is None


def test_direct_partial_close_fill_cannot_read_or_modify_another_account_order(tmp_path):
    store = PaperOrderStateStore(tmp_path / "direct-cross-account-close.sqlite3")
    account_a = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="account-a",
    )
    account_b = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="account-b",
    )
    service_a = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=account_a),
        order_state_store=store, account_key="account-a",
    )
    account_a.open_position("BTCUSDT", "long", 0.1, 100, 90)
    registered = service_a.register_partial_close_order(0.1)
    before_a = store.load_account_snapshot("account-a")
    before_b = store.load_account_snapshot("account-b")

    with pytest.raises(KeyError, match="订单不存在"):
        account_b.apply_partial_close_fill(
            registered["order_id"], 0.04, 110,
            expected_order_version=registered["version"],
            event_id="cross-account-close-attempt",
        )

    assert store.get_order_for_account("account-a", registered["order_id"]).status == "SUBMITTED"
    assert store.load_account_snapshot("account-a") == before_a
    assert store.load_account_snapshot("account-b") == before_b
    assert account_a.position.quantity == pytest.approx(0.1)
    assert account_b.position is None


def test_direct_paper_trader_open_fill_replay_restores_stale_worker_snapshot(tmp_path):
    store = PaperOrderStateStore(tmp_path / "direct-open-replay.sqlite3")
    primary = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="direct-open-replay",
    )
    stale = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="direct-open-replay",
    )
    service = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=primary),
        order_state_store=store,
        account_key="direct-open-replay",
    )
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=90,
    )
    assert registered["status"] == "submitted"

    first = primary.apply_partial_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=registered["version"],
        event_id="direct-open-replay-fill",
        stop_loss=90,
    )
    assert first["status"] == "partially_filled"
    assert stale.position is None

    replay = stale.apply_partial_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=registered["version"],
        event_id="direct-open-replay-fill",
        stop_loss=90,
    )

    assert replay["status"] == "duplicate"
    assert stale.position is not None
    assert stale.position.quantity == pytest.approx(0.01)
    assert stale.balance == pytest.approx(primary.balance)
    assert stale._state_version == replay["account_version"]


def test_direct_paper_trader_close_fill_replay_restores_stale_worker_snapshot(tmp_path):
    store = PaperOrderStateStore(tmp_path / "direct-close-replay.sqlite3")
    primary = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="direct-close-replay",
    )
    stale = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="direct-close-replay",
    )
    service = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=primary),
        order_state_store=store,
        account_key="direct-close-replay",
    )
    primary.open_position("BTCUSDT", "long", 0.1, 100, 90)
    registered = service.register_partial_close_order(0.1)
    assert registered["status"] == "submitted"

    first = primary.apply_partial_close_fill(
        registered["order_id"], 0.04, 110,
        expected_order_version=registered["version"],
        event_id="direct-close-replay-fill",
    )
    assert first["status"] == "partially_closed"
    assert stale.position is None

    replay = stale.apply_partial_close_fill(
        registered["order_id"], 0.04, 110,
        expected_order_version=registered["version"],
        event_id="direct-close-replay-fill",
    )

    assert replay["status"] == "duplicate"
    assert stale.position is not None
    assert stale.position.quantity == pytest.approx(0.06)
    assert stale.balance == pytest.approx(primary.balance)
    assert stale._state_version == replay["account_version"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("fill_quantity", None),
        ("fill_quantity", True),
        ("fill_quantity", "0.01"),
        ("fill_quantity", 0),
        ("fill_quantity", -0.01),
        ("fill_quantity", float("nan")),
        ("fill_quantity", float("inf")),
        ("fill_price", None),
        ("fill_price", True),
        ("fill_price", "100"),
        ("fill_price", 0),
        ("fill_price", -100),
        ("fill_price", float("nan")),
        ("fill_price", float("inf")),
    ],
)
def test_open_fill_rejects_invalid_numeric_inputs_without_mutation(tmp_path, field, value):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )
    kwargs = {
        "fill_quantity": 0.01,
        "fill_price": 100,
        "expected_order_version": registered["version"],
        "event_id": f"invalid-open-{field}-{str(value)}",
    }
    kwargs[field] = value

    result = service.apply_open_fill(registered["order_id"], **kwargs)

    assert result["status"] == "rejected"
    assert trader.position is None
    assert trader.balance == 200
    order = store.get_order(registered["order_id"])
    assert order.status == "SUBMITTED"
    assert order.filled_quantity == 0


@pytest.mark.parametrize(
    "field,value",
    [
        ("fill_quantity", None),
        ("fill_quantity", True),
        ("fill_quantity", "0.01"),
        ("fill_quantity", 0),
        ("fill_quantity", -0.01),
        ("fill_quantity", float("nan")),
        ("fill_quantity", float("inf")),
        ("fill_price", None),
        ("fill_price", True),
        ("fill_price", "100"),
        ("fill_price", 0),
        ("fill_price", -100),
        ("fill_price", float("nan")),
        ("fill_price", float("inf")),
    ],
)
def test_close_fill_rejects_invalid_numeric_inputs_without_mutation(tmp_path, field, value):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    registered = service.register_partial_close_order(0.1)
    original_balance = trader.balance
    original_quantity = trader.position.quantity
    kwargs = {
        "fill_quantity": 0.04,
        "fill_price": 110,
        "expected_order_version": registered["version"],
        "event_id": f"invalid-close-{field}-{str(value)}",
    }
    kwargs[field] = value

    result = service.apply_close_fill(registered["order_id"], **kwargs)

    assert result["status"] == "rejected"
    assert trader.position.quantity == original_quantity
    assert trader.balance == original_balance
    order = store.get_order(registered["order_id"])
    assert order.status == "SUBMITTED"
    assert order.filled_quantity == 0


@pytest.mark.parametrize("invalid_value", ["maybe", "enabled", "2", "true-ish"])
def test_service_rejects_ambiguous_account_lease_environment(
    tmp_path, monkeypatch, invalid_value,
):
    store = PaperOrderStateStore(tmp_path / "invalid-lease-env.sqlite3")
    monkeypatch.setenv("PAPER_REQUIRE_ACCOUNT_LEASE", invalid_value)
    with pytest.raises(ValueError, match="PAPER_REQUIRE_ACCOUNT_LEASE"):
        PaperTradingService(
            order_state_store=store,
            account_key="invalid-lease-env",
        )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("true", True), ("1", True), ("yes", True), ("on", True),
        ("false", False), ("0", False), ("no", False), ("off", False),
        ("", False),
    ],
)
def test_account_lease_environment_boolean_parser(monkeypatch, raw, expected):
    from backend.trading.paper_trading_service import _parse_bool_env

    monkeypatch.setenv("PAPER_REQUIRE_ACCOUNT_LEASE", raw)
    assert _parse_bool_env("PAPER_REQUIRE_ACCOUNT_LEASE") is expected


def test_service_uses_synchronized_websocket_depth_for_paper_execution(monkeypatch, tmp_path):
    monkeypatch.setenv("PAPER_ORDER_DB_PATH", str(tmp_path / "ws-depth-paper.sqlite3"))
    monkeypatch.setenv("PAPER_ACCOUNT_KEY", "ws-depth-paper")
    monkeypatch.setenv("PAPER_REQUIRE_ACCOUNT_LEASE", "false")
    service, trader = make_service(monkeypatch)
    calls = []

    class DepthSource:
        def get_book(self, symbol, *, max_age_ms):
            calls.append((symbol, max_age_ms))
            book = make_order_book(symbol, make_trending_klines()[-1]["close"])
            book.update({"synchronized": True, "age_ms": 25, "timestamp": int(time.time() * 1000)})
            return book

    service.depth_websocket = DepthSource()
    result = service.evaluate_symbol("BTCUSDT", execute=True)

    assert result["status"] == "executed"
    assert calls == [("BTCUSDT", 5000)]
    assert trader.position is not None


@pytest.mark.parametrize("book", [
    {"status": "stale", "synchronized": False, "age_ms": 5001, "message": "stale"},
    {"status": "error", "synchronized": False, "message": "sequence gap"},
    {"status": "success", "synchronized": False, "age_ms": 1},
    {"status": "success", "synchronized": True, "age_ms": 5001},
    {"status": "success", "synchronized": True},
    {"status": "success", "synchronized": True, "age_ms": 1, "last_update_id": 1, "symbol": "BTCUSDT"},
])
def test_service_rejects_unsynchronized_or_stale_websocket_depth(monkeypatch, book, tmp_path):
    monkeypatch.setenv("PAPER_ORDER_DB_PATH", str(tmp_path / "ws-depth-reject.sqlite3"))
    monkeypatch.setenv("PAPER_ACCOUNT_KEY", "ws-depth-reject")
    monkeypatch.setenv("PAPER_REQUIRE_ACCOUNT_LEASE", "false")
    service, trader = make_service(monkeypatch)

    class DepthSource:
        def get_book(self, symbol, *, max_age_ms):
            return {**book, "symbol": symbol}

    service.depth_websocket = DepthSource()
    result = service.evaluate_symbol("BTCUSDT", execute=True)

    assert result["status"] == "rejected"
    assert result["stage"] == "order_book"
    assert trader.position is None
    assert service.order_state_store.list_orders() == []


def test_service_rejects_invalid_depth_websocket_configuration(monkeypatch, tmp_path):
    monkeypatch.setenv("PAPER_ORDER_DB_PATH", str(tmp_path / "ws-depth-invalid.sqlite3"))
    monkeypatch.setenv("PAPER_ACCOUNT_KEY", "ws-depth-invalid")
    monkeypatch.setenv("PAPER_REQUIRE_ACCOUNT_LEASE", "false")
    service, _ = make_service(monkeypatch)
    with pytest.raises(ValueError, match="depth_websocket"):
        service.depth_websocket = object()
        # Constructor-level validation is tested with a fresh instance below.
        PaperTradingService(depth_websocket=object())


def test_market_data_gap_uses_fresh_rest_quote_to_trigger_existing_position_stop(monkeypatch):
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: {
            "status": "success",
            "symbol": symbol,
            "price": 90,
            "timestamp": int(time.time() * 1000),
        },
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
        take_profit=110,
    )

    result = service.handle_market_data_gap({
        "symbol": "btcusdt",
        "status": "websocket_closed",
        "requires_rest_reconciliation": True,
    })

    assert result["status"] == "closed"
    assert result["source"] == "public_rest_gap_protection"
    assert result["trade"]["reason"] == "stop_loss"
    assert trader.position is None


def test_market_data_gap_rest_quote_failure_does_not_mutate_position(monkeypatch):
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: {
            "status": "error",
            "symbol": symbol,
            "message": "REST unavailable",
        },
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
        take_profit=110,
    )

    result = service.handle_market_data_gap({
        "symbol": "BTCUSDT",
        "requires_rest_reconciliation": True,
    })

    assert result["status"] == "reconciliation_required"
    assert trader.position is not None
    assert trader.history == []


def test_market_data_gap_does_not_fetch_quote_for_unrelated_symbol(monkeypatch):
    calls = []
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: calls.append(symbol),
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    result = service.handle_market_data_gap({"symbol": "ETHUSDT"})

    assert result["status"] == "ignored"
    assert calls == []
    assert trader.position is not None


def test_periodic_position_guard_uses_fresh_rest_quote_to_trigger_stop(monkeypatch):
    calls = []
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: (
            calls.append(symbol)
            or {
                "status": "success",
                "symbol": symbol,
                "price": 90,
                "timestamp": int(time.time() * 1000),
            }
        ),
    )
    trader.open_position(
        symbol="BTCUSDT", side="long", quantity=0.1,
        entry_price=100, stop_loss=95, take_profit=110,
    )

    result = service.monitor_open_position_once()

    assert calls == ["BTCUSDT"]
    assert result["status"] == "closed"
    assert result["source"] == "periodic_rest_position_guard"
    assert result["trade"]["reason"] == "stop_loss"
    assert trader.position is None


def test_periodic_position_guard_does_not_fetch_when_no_position(monkeypatch):
    calls = []
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: calls.append(symbol),
    )

    result = service.monitor_open_position_once()

    assert result["status"] == "ignored"
    assert calls == []
    assert trader.position is None


def test_periodic_position_guard_rest_failure_preserves_open_position(monkeypatch):
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: {
            "status": "error", "symbol": symbol,
        },
    )
    trader.open_position(
        symbol="BTCUSDT", side="long", quantity=0.1,
        entry_price=100, stop_loss=95,
    )

    result = service.monitor_open_position_once()

    assert result["status"] == "reconciliation_required"
    assert trader.position is not None
    assert trader.history == []


def test_periodic_position_guard_rejects_wrong_symbol_and_stale_quote(monkeypatch):
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: {
            "status": "success",
            "symbol": "ETHUSDT",
            "price": 90,
            "timestamp": int(time.time() * 1000) - 120000,
        },
    )
    trader.open_position(
        symbol="BTCUSDT", side="long", quantity=0.1,
        entry_price=100, stop_loss=95,
    )

    result = service.monitor_open_position_once()

    assert result["status"] == "reconciliation_required"
    assert trader.position is not None
    assert trader.history == []


def test_position_guard_thread_starts_once_runs_and_stops(monkeypatch):
    service, trader = make_service(monkeypatch)
    called = threading.Event()
    original = service.monitor_open_position_once

    def observed_once():
        called.set()
        return original()

    monkeypatch.setattr(service, "monitor_open_position_once", observed_once)

    assert service.start_position_guard(interval_seconds=1) is True
    assert called.wait(2)
    assert service.start_position_guard(interval_seconds=1) is False
    status = service.get_position_guard_status()
    assert status["mode"] == "paper_only"
    assert status["running"] is True
    assert status["interval_seconds"] == 1.0
    assert service.stop_position_guard(timeout=2) is True
    assert service.get_position_guard_status()["running"] is False


@pytest.mark.parametrize("interval", [0, 0.5, 301, float("nan"), True])
def test_position_guard_rejects_invalid_polling_interval(monkeypatch, interval):
    service, trader = make_service(monkeypatch)
    with pytest.raises(ValueError):
        service.start_position_guard(interval_seconds=interval)



def test_service_close_stops_position_guard_before_returning(monkeypatch):
    service, trader = make_service(monkeypatch)
    called = threading.Event()
    monkeypatch.setattr(
        service, "monitor_open_position_once",
        lambda: (called.set() or {"status": "ignored"}),
    )

    assert service.start_position_guard(interval_seconds=1) is True
    assert called.wait(2)

    # close()必须先结束REST保护线程；默认未启用账户租约时也不能提前返回。
    service.close()

    assert service.get_position_guard_status()["running"] is False
    assert service._position_guard_thread is None
    with pytest.raises(RuntimeError, match="服务已关闭"):
        service.start_position_guard(interval_seconds=1)


def test_service_close_refuses_to_release_lease_if_guard_wont_stop(monkeypatch):
    service, trader = make_service(monkeypatch)
    monkeypatch.setattr(service, "stop_position_guard", lambda timeout=5.0: False)

    with pytest.raises(RuntimeError, match="拒绝释放账户租约"):
        service.close()

    # 关闭失败时不应先停止租约心跳，避免守护线程仍可能写账却失去租约保护。
    assert service._lease_heartbeat_stop.is_set() is False



def test_execution_readiness_blocks_unresolved_order_after_restart(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )
    assert registered["status"] == "submitted"

    readiness = service.get_execution_readiness()

    assert readiness["status"] == "reconciliation_required"
    assert registered["order_id"] in readiness["active_order_ids"]
    assert trader.position is None


def test_execution_readiness_requires_explicit_refresh_for_stale_worker(tmp_path):
    store = PaperOrderStateStore(tmp_path / "stale-worker-readiness.sqlite3")
    primary_trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="stale-worker-readiness",
    )
    primary = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=primary_trader),
        order_state_store=store, account_key="stale-worker-readiness",
    )
    stale_trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="stale-worker-readiness",
    )
    stale = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=stale_trader),
        order_state_store=store, account_key="stale-worker-readiness",
    )

    primary_trader.open_position(
        "BTCUSDT", "long", 0.1, 100, 95,
    )
    readiness = stale.get_execution_readiness()

    assert readiness["status"] == "reconciliation_required"
    assert readiness["worker_account_version"] < readiness["persisted_account_version"]
    refreshed = stale.refresh_account_from_store()
    assert refreshed["status"] == "refreshed"
    assert stale.get_execution_readiness()["status"] == "ready"
    assert stale_trader.position.symbol == "BTCUSDT"


def test_execution_readiness_fails_closed_when_snapshot_unavailable(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)

    def unavailable(_account_key):
        raise OSError("simulated SQLite read failure")

    monkeypatch.setattr(store, "load_account_snapshot", unavailable)
    readiness = service.get_execution_readiness()

    assert readiness["status"] == "reconciliation_required"
    assert "不可读取" in readiness["reason"]



def test_execute_path_blocks_before_market_data_when_account_has_unresolved_order(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )
    calls = []

    def forbidden_fetch(**kwargs):
        calls.append(kwargs)
        raise AssertionError("未决订单状态下不应继续拉取行情")

    monkeypatch.setattr(service.kline_provider, "fetch_and_cache", forbidden_fetch)

    result = service.evaluate_symbol("ETHUSDT", execute=True)

    assert result["status"] == "reconciliation_required"
    assert registered["order_id"] in result["active_order_ids"]
    assert calls == []
    assert trader.position is None



def test_execution_readiness_rejects_semantically_corrupt_account_snapshot(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    original = store.load_account_snapshot(service.account_key)
    tampered = {
        **original,
        "state": {**original["state"], "balance": -10.0, "bankrupt": False},
    }
    monkeypatch.setattr(
        store, "load_account_snapshot", lambda _account_key: tampered,
    )

    readiness = service.get_execution_readiness()

    assert readiness["status"] == "reconciliation_required"
    assert "语义校验失败" in readiness["reason"]
    assert trader.position is None



def test_open_partial_fill_racing_cancel_request_is_preserved_before_cancel_terminal(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )
    pending = service.request_order_cancel(
        registered["order_id"], event_id="open-cancel-request-race",
        expected_order_version=registered["version"],
    )
    assert pending["status"] == "cancel_pending"

    # A fill acknowledged while cancellation is pending remains a valid fill.
    filled = service.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=pending["version"],
        event_id="open-fill-during-cancel",
    )
    assert filled["status"] == "partially_filled"
    assert filled["order"].status == "CANCEL_PENDING"
    assert trader.position.quantity == pytest.approx(0.01)

    cancelled = service.confirm_order_cancel(
        registered["order_id"], event_id="open-cancel-confirm-race",
        expected_order_version=filled["order"].version,
    )
    assert cancelled["status"] == "cancelled"
    persisted = store.load_account_snapshot("partial-service-test")
    order = store.get_order(registered["order_id"])
    assert order.status == "CANCELLED"
    assert order.filled_quantity == pytest.approx(0.01)
    assert persisted["state"]["position"]["quantity"] == pytest.approx(0.01)
    assert trader.position.quantity == pytest.approx(0.01)


def test_fill_after_confirmed_cancel_is_rejected_without_account_mutation(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )
    pending = service.request_order_cancel(
        registered["order_id"], event_id="open-cancel-request-first",
        expected_order_version=registered["version"],
    )
    cancelled = service.confirm_order_cancel(
        registered["order_id"], event_id="open-cancel-confirm-first",
        expected_order_version=pending["version"],
    )
    assert cancelled["status"] == "cancelled"
    before = store.load_account_snapshot("partial-service-test")

    late_fill = service.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=cancelled["version"],
        event_id="open-late-fill-after-cancel",
    )
    assert late_fill["status"] == "rejected"
    assert store.get_order(registered["order_id"]).status == "CANCELLED"
    assert store.get_order(registered["order_id"]).filled_quantity == 0
    assert store.load_account_snapshot("partial-service-test") == before
    assert trader.position is None



def test_partial_close_commit_then_process_crash_recovers_without_double_realization(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    registered = service.register_partial_close_order(0.1)
    original_commit = store.commit_account_partial_fill

    def commit_then_crash(*args, **kwargs):
        original_commit(*args, **kwargs)
        raise RuntimeError("simulated process death after close fill commit")

    monkeypatch.setattr(store, "commit_account_partial_fill", commit_then_crash)
    failed = service.apply_close_fill(
        registered["order_id"], 0.04, 110,
        expected_order_version=registered["version"],
        event_id="close-fill-commit-before-crash",
    )
    assert failed["status"] == "reconciliation_required"
    assert trader.position.quantity == pytest.approx(0.1)
    assert len(trader.history) == 0

    persisted = store.load_account_snapshot("partial-service-test")
    assert persisted["state"]["position"]["quantity"] == pytest.approx(0.06)
    assert store.get_order(registered["order_id"]).filled_quantity == pytest.approx(0.04)

    recovered_store = PaperOrderStateStore(tmp_path / "paper-service-partial.sqlite3")
    recovered_trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=recovered_store, account_key="partial-service-test",
    )
    recovered_service = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=recovered_trader),
        order_state_store=recovered_store,
        account_key="partial-service-test",
    )
    assert recovered_trader.position.quantity == pytest.approx(0.06)
    assert recovered_trader.position.realized_quantity == pytest.approx(0.04)
    assert len(recovered_trader.history) == 0

    replay = recovered_service.apply_close_fill(
        registered["order_id"], 0.04, 110,
        expected_order_version=registered["version"],
        event_id="close-fill-commit-before-crash",
    )
    assert replay["status"] == "duplicate"
    assert recovered_trader.position.quantity == pytest.approx(0.06)
    assert recovered_trader.position.realized_quantity == pytest.approx(0.04)
    assert store.get_order(registered["order_id"]).filled_quantity == pytest.approx(0.04)



def test_stale_service_after_lease_takeover_cannot_mutate_position_or_snapshot(tmp_path):
    store = PaperOrderStateStore(tmp_path / "lease-takeover-fence.sqlite3")
    first = PaperTradingService(
        order_state_store=store, account_key="lease-fence",
        require_account_lease=True,
    )
    first_trader = first.trading_engine.paper_trader
    first_trader.open_position("BTCUSDT", "long", 0.005, 100, 90)
    before = store.load_account_snapshot("lease-fence")
    original_owner = first.account_lease_owner_id

    # Stop only the old heartbeat, then hand the lease to a replacement service.
    first._lease_heartbeat_stop.set()
    heartbeat = first._lease_heartbeat_thread
    if heartbeat is not None:
        heartbeat.join(timeout=2)
        assert not heartbeat.is_alive()
    assert store.release_account_lease("lease-fence", original_owner) is True

    replacement = PaperTradingService(
        order_state_store=PaperOrderStateStore(tmp_path / "lease-takeover-fence.sqlite3"),
        account_key="lease-fence",
        require_account_lease=True,
    )
    assert replacement._account_lease_acquired is True

    # The stale worker still believes it once held the lease; its renewal must
    # fail before update_price can mutate the in-memory or persisted position.
    blocked = first.update_price("BTCUSDT", 80, int(time.time() * 1000))
    assert blocked["status"] == "reconciliation_required"
    assert "租约丢失" in blocked["reason"]
    after = store.load_account_snapshot("lease-fence")
    assert after == before
    assert first_trader.position.quantity == pytest.approx(0.005)
    assert first_trader.balance == pytest.approx(before["state"]["balance"])

    assert first.close() is False
    assert replacement.close() is True



def test_partial_close_fill_during_cancel_pending_is_preserved_and_remaining_order_cancelled(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.02, 100, 90)
    registered = service.register_partial_close_order(0.02)
    pending = service.request_order_cancel(
        registered["order_id"], event_id="close-cancel-request-race",
        expected_order_version=registered["version"],
    )
    filled = service.apply_close_fill(
        registered["order_id"], 0.01, 110,
        expected_order_version=pending["version"],
        event_id="close-fill-during-cancel",
    )
    assert filled["status"] == "partially_closed"
    assert filled["order"].status == "CANCEL_PENDING"
    assert trader.position.quantity == pytest.approx(0.01)

    cancelled = service.confirm_order_cancel(
        registered["order_id"], event_id="close-cancel-confirm-race",
        expected_order_version=filled["order"].version,
    )
    assert cancelled["status"] == "cancelled"
    order = store.get_order(registered["order_id"])
    persisted = store.load_account_snapshot("partial-service-test")
    assert order.status == "CANCELLED"
    assert order.filled_quantity == pytest.approx(0.01)
    assert trader.position.quantity == pytest.approx(0.01)
    assert trader.position.close_order_id is None
    assert persisted["state"]["position"]["quantity"] == pytest.approx(0.01)
    assert persisted["state"]["position"]["close_order_id"] is None


def test_partial_close_fill_after_confirmed_cancel_is_rejected_without_realization(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.02, 100, 90)
    registered = service.register_partial_close_order(0.02)
    pending = service.request_order_cancel(
        registered["order_id"], event_id="close-cancel-request-first",
        expected_order_version=registered["version"],
    )
    cancelled = service.confirm_order_cancel(
        registered["order_id"], event_id="close-cancel-confirm-first",
        expected_order_version=pending["version"],
    )
    assert cancelled["status"] == "cancelled"
    before = store.load_account_snapshot("partial-service-test")

    late_fill = service.apply_close_fill(
        registered["order_id"], 0.01, 110,
        expected_order_version=cancelled["version"],
        event_id="close-late-fill-after-cancel",
    )
    assert late_fill["status"] == "rejected"
    assert store.get_order(registered["order_id"]).status == "CANCELLED"
    assert store.get_order(registered["order_id"]).filled_quantity == 0
    assert store.load_account_snapshot("partial-service-test") == before
    assert trader.position.quantity == pytest.approx(0.02)
    assert trader.position.realized_quantity == 0
    assert trader.history == []


def test_service_fetches_configured_higher_timeframes_and_passes_them_to_engine(monkeypatch):
    service, _ = make_service(monkeypatch)
    calls = []
    original_fetch = service.kline_provider.fetch_and_cache

    def fetch(**kwargs):
        calls.append(kwargs["interval"])
        return original_fetch(**kwargs)

    monkeypatch.setattr(service.kline_provider, "fetch_and_cache", fetch)
    captured = {}

    def analyze(**kwargs):
        captured.update(kwargs)
        return {
            "status": "hold", "symbol": kwargs["symbol"],
            "decision": "HOLD", "reasons": ["test"],
        }

    monkeypatch.setattr(service.trading_engine, "analyze", analyze)
    service.confirmation_intervals = ("15m", "1h")
    result = service.evaluate_symbol("BTCUSDT", execute=False)

    assert result["status"] == "hold"
    assert calls == ["5m", "15m", "1h"]
    assert set(captured["timeframe_klines"]) == {"15m", "1h"}


def test_service_holds_if_higher_timeframe_data_is_unavailable(monkeypatch):
    service, _ = make_service(monkeypatch)
    original_fetch = service.kline_provider.fetch_and_cache

    def fetch(**kwargs):
        if kwargs["interval"] == "1h":
            return {"status": "error", "message": "unavailable"}
        return original_fetch(**kwargs)

    monkeypatch.setattr(service.kline_provider, "fetch_and_cache", fetch)
    service.confirmation_intervals = ("15m", "1h")
    result = service.evaluate_symbol("BTCUSDT", execute=False)

    assert result["status"] == "hold"
    assert "1h确认行情不可用" in result["reasons"][0]

def test_open_fill_runtime_failure_survives_followup_order_read_failure(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )
    original_get = store.get_order_for_account
    reads = 0

    def fail_commit(*_args, **_kwargs):
        raise RuntimeError("simulated account/order CAS conflict")

    def fail_followup_read(account_key, order_id):
        nonlocal reads
        reads += 1
        if reads > 1:
            raise OSError("simulated follow-up order read failure")
        return original_get(account_key, order_id)

    monkeypatch.setattr(trader, "apply_partial_open_fill", fail_commit)
    monkeypatch.setattr(store, "get_order_for_account", fail_followup_read)
    result = service.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=registered["version"],
        event_id="open-fill-followup-order-read-failure",
    )

    assert result["status"] == "reconciliation_required"
    assert result["order_status"] is None
    assert result["order_read_error"] == "OSError"
    assert trader.position is None
    assert trader.balance == 200


def test_open_fill_unexpected_commit_exception_returns_reconciliation_required(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )

    def fail_commit(*_args, **_kwargs):
        raise OSError("simulated SQLite commit failure")

    monkeypatch.setattr(trader, "apply_partial_open_fill", fail_commit)
    result = service.apply_open_fill(
        registered["order_id"], 0.01, 100,
        expected_order_version=registered["version"],
        event_id="open-fill-unexpected-commit-failure",
    )

    assert result["status"] == "reconciliation_required"
    assert "OSError" in result["reason"]
    assert trader.position is None
    assert trader.balance == 200
    assert store.get_order(registered["order_id"]).filled_quantity == 0


def test_close_fill_unexpected_commit_exception_returns_reconciliation_required(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    registered = service.register_partial_close_order(0.1)
    original_quantity = trader.position.quantity
    original_balance = trader.balance

    def fail_commit(*_args, **_kwargs):
        raise OSError("simulated SQLite close commit failure")

    monkeypatch.setattr(trader, "apply_partial_close_fill", fail_commit)
    result = service.apply_close_fill(
        registered["order_id"], 0.04, 110,
        expected_order_version=registered["version"],
        event_id="close-fill-unexpected-commit-failure",
    )

    assert result["status"] == "reconciliation_required"
    assert "OSError" in result["reason"]
    assert trader.position.quantity == original_quantity
    assert trader.balance == original_balance
    assert store.get_order(registered["order_id"]).filled_quantity == 0


def test_cancel_request_fails_closed_when_order_read_is_unavailable(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )

    def unavailable_order(*_args, **_kwargs):
        raise OSError("simulated cancel order read failure")

    monkeypatch.setattr(store, "get_order_for_account", unavailable_order)
    result = service.request_order_cancel(
        registered["order_id"], event_id="cancel-order-read-unavailable",
        expected_order_version=registered["version"],
    )

    assert result["status"] == "reconciliation_required"
    assert "OSError" in result["reason"]
    assert store.get_order(registered["order_id"]).status == "SUBMITTED"


def test_cancel_request_fails_closed_when_intent_read_is_unavailable(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )

    def unavailable_intent(*_args, **_kwargs):
        raise OSError("simulated cancel intent read failure")

    monkeypatch.setattr(store, "get_order_intent", unavailable_intent)
    result = service.request_order_cancel(
        registered["order_id"], event_id="cancel-intent-read-unavailable",
        expected_order_version=registered["version"],
    )

    assert result["status"] == "reconciliation_required"
    assert "OSError" in result["reason"]
    assert store.get_order(registered["order_id"]).status == "SUBMITTED"


def test_cancel_request_fails_closed_when_event_commit_raises_unexpected_error(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    registered = service.register_partial_open_order(
        "BTCUSDT", "long", 0.02, stop_loss=95,
    )

    def fail_event(*_args, **_kwargs):
        raise OSError("simulated cancel event commit failure")

    monkeypatch.setattr(store, "apply_event", fail_event)
    result = service.request_order_cancel(
        registered["order_id"], event_id="cancel-event-commit-failure",
        expected_order_version=registered["version"],
    )

    assert result["status"] == "reconciliation_required"
    assert "OSError" in result["reason"]
    assert store.get_order(registered["order_id"]).status == "SUBMITTED"


def test_cancel_confirmation_fails_closed_on_unexpected_snapshot_commit_error(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    registered = service.register_partial_close_order(0.1)
    pending = service.request_order_cancel(
        registered["order_id"], event_id="cancel-confirm-setup",
        expected_order_version=registered["version"],
    )
    assert pending["status"] == "cancel_pending"

    def fail_snapshot(*_args, **_kwargs):
        raise OSError("simulated cancel snapshot commit failure")

    monkeypatch.setattr(trader, "_persist_state", fail_snapshot)
    result = service.confirm_order_cancel(
        registered["order_id"], event_id="cancel-confirm-commit-failure",
        expected_order_version=pending["version"],
    )

    assert result["status"] == "reconciliation_required"
    assert "OSError" in result["reason"]
    assert trader.position.close_order_id == registered["order_id"]
    assert store.get_order(registered["order_id"]).status == "CANCEL_PENDING"

def test_cancel_confirmation_fails_closed_when_order_read_is_unavailable(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    registered = service.register_partial_close_order(0.1)
    pending = service.request_order_cancel(
        registered["order_id"], event_id="cancel-confirm-order-read-setup",
        expected_order_version=registered["version"],
    )
    assert pending["status"] == "cancel_pending"

    def unavailable_order(*_args, **_kwargs):
        raise OSError("simulated cancel confirmation order read failure")

    monkeypatch.setattr(store, "get_order_for_account", unavailable_order)
    result = service.confirm_order_cancel(
        registered["order_id"], event_id="cancel-confirm-order-read-failure",
        expected_order_version=pending["version"],
    )

    assert result["status"] == "reconciliation_required"
    assert "OSError" in result["reason"]
    assert store.get_order(registered["order_id"]).status == "CANCEL_PENDING"
    assert trader.position.close_order_id == registered["order_id"]


def test_cancel_confirmation_fails_closed_when_intent_read_is_unavailable(tmp_path, monkeypatch):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    registered = service.register_partial_close_order(0.1)
    pending = service.request_order_cancel(
        registered["order_id"], event_id="cancel-confirm-intent-read-setup",
        expected_order_version=registered["version"],
    )
    assert pending["status"] == "cancel_pending"

    def unavailable_intent(*_args, **_kwargs):
        raise OSError("simulated cancel confirmation intent read failure")

    monkeypatch.setattr(store, "get_order_intent", unavailable_intent)
    result = service.confirm_order_cancel(
        registered["order_id"], event_id="cancel-confirm-intent-read-failure",
        expected_order_version=pending["version"],
    )

    assert result["status"] == "reconciliation_required"
    assert "OSError" in result["reason"]
    assert store.get_order(registered["order_id"]).status == "CANCEL_PENDING"
    assert trader.position.close_order_id == registered["order_id"]

def test_emergency_close_uses_fresh_rest_quote_and_persists_operator_audit(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.1, 100, 95)
    service.price_source = lambda symbol: {
        "status": "success",
        "symbol": symbol,
        "price": 99.0,
        "timestamp": time.time(),
    }

    result = service.emergency_close_position(
        reason="manual risk shutdown",
        actor="risk-operator",
    )

    assert result["status"] == "closed"
    assert result["operator_id"] == "risk-operator"
    assert result["source"] == "fresh_public_rest_quote"
    assert result["reference_price"] == 99.0
    assert result["mode"] == "paper_only"
    assert trader.position is None
    assert "emergency_close:risk-operator:manual risk shutdown" in result["trade"]["reason"]
    orders = store.list_orders(account_key="partial-service-test")
    assert len(orders) == 1
    assert orders[0].status == "FILLED"


def test_emergency_close_rejects_stale_quote_without_mutating_position(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.1, 100, 95)
    original_quantity = trader.position.quantity
    service.price_source = lambda symbol: {
        "status": "success",
        "symbol": symbol,
        "price": 99.0,
        "timestamp": time.time() - 60,
    }

    result = service.emergency_close_position(
        reason="manual risk shutdown",
        actor="risk-operator",
    )

    assert result["status"] == "reconciliation_required"
    assert result["position_unchanged"] is True
    assert trader.position.quantity == original_quantity
    assert store.list_orders(account_key="partial-service-test") == []


def test_emergency_close_rejects_wrong_symbol_and_invalid_price(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.1, 100, 95)
    service.price_source = lambda symbol: {
        "status": "success",
        "symbol": "ETHUSDT",
        "price": "99.0",
        "timestamp": time.time(),
    }

    result = service.emergency_close_position(
        reason="manual risk shutdown",
        actor="risk-operator",
    )

    assert result["status"] == "reconciliation_required"
    assert result["position_unchanged"] is True
    assert trader.position is not None
    assert store.list_orders(account_key="partial-service-test") == []


def test_emergency_close_price_source_exception_preserves_position(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    trader.open_position("BTCUSDT", "long", 0.1, 100, 95)

    def unavailable(_symbol):
        raise OSError("simulated REST outage")

    service.price_source = unavailable
    result = service.emergency_close_position(
        reason="manual risk shutdown",
        actor="risk-operator",
    )

    assert result["status"] == "reconciliation_required"
    assert "OSError" in result["reason"]
    assert result["position_unchanged"] is True
    assert trader.position is not None
    assert store.list_orders(account_key="partial-service-test") == []


def test_emergency_close_requires_position_and_valid_operator(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    calls = []
    service.price_source = lambda symbol: calls.append(symbol)

    no_position = service.emergency_close_position(
        reason="manual risk shutdown",
        actor="risk-operator",
    )
    assert no_position["status"] == "rejected"
    assert calls == []

    trader.open_position("BTCUSDT", "long", 0.1, 100, 95)
    invalid_actor = service.emergency_close_position(
        reason="manual risk shutdown",
        actor=" " * 129,
    )
    assert invalid_actor["status"] == "rejected"
    assert trader.position is not None
    assert calls == []


def test_service_dispatches_market_alerts_only_when_explicitly_requested(monkeypatch):
    service, _ = make_service(monkeypatch)
    monitor = MarketDataMonitor(max_delay=1)
    timestamp_ms = int(time.time() * 1000)
    assert monitor.check({
        "symbol": "BTCUSDT",
        "price": 100,
        "timestamp": timestamp_ms,
    })
    service.market_data_monitor = monitor

    sent = []
    dispatcher = MarketAlertDispatcher(sent.append, cooldown_seconds=0)
    now_ms = timestamp_ms + 2000

    health = service.get_market_data_health(now_ms=now_ms)
    assert health["status"] == "degraded"
    assert sent == []

    results = service.dispatch_market_data_alerts(
        dispatcher,
        now_ms=now_ms,
    )

    assert len(results) == 1
    assert len(sent) == 1
    assert sent[0]["category"] == "stale_market_data"
    assert sent[0]["symbol"] == "BTCUSDT"
    assert sent[0]["details"]["max_delay_seconds"] == 1


def test_service_market_alert_dispatch_rejects_invalid_dispatcher(monkeypatch):
    service, _ = make_service(monkeypatch)
    with pytest.raises(ValueError, match="dispatcher必须提供dispatch方法"):
        service.dispatch_market_data_alerts(object())



def test_account_risk_alert_dispatch_reports_pause_and_bankruptcy_not_loss_count(tmp_path):
    service, trader, store = make_store_backed_service(tmp_path)
    sent = []
    dispatcher = MarketAlertDispatcher(sent.append, cooldown_seconds=0)

    trader.bankrupt = True
    trader.account_risk_manager.consecutive_losses = trader.max_consecutive_losses
    service.pause_new_entries(reason="operator safety pause", actor="test-operator")

    results = service.dispatch_account_risk_alerts(dispatcher)

    categories = {event["category"] for event in sent}
    assert categories == {
        "account_bankrupt",
        "account_trading_paused",
    }
    assert len(results) == 2
    assert all(event["severity"] in {"warning", "critical"} for event in sent)
    assert store.get_account_control(service.account_key)["paused"] is True
    assert trader.bankrupt is True
    assert trader.account_risk_manager.consecutive_losses == trader.max_consecutive_losses


def test_cross_day_attribution_halt_alert_is_read_only(tmp_path):
    service, trader, _ = make_store_backed_service(tmp_path)
    risk = trader.account_risk_manager
    risk.daily_attribution_complete = False
    risk.daily_halted = True
    risk.daily_net_pnl = -4.0
    risk.day_start_balance = 200.0
    risk.consecutive_losses = 1
    risk.halt_reason = "跨日持仓盯市间隔超过5分钟，日内盈亏归属不完整，暂停新开仓"
    before = risk.snapshot()
    sent = []

    service.dispatch_account_risk_alerts(
        MarketAlertDispatcher(sent.append, cooldown_seconds=0)
    )

    assert len(sent) == 1
    assert sent[0]["category"] == "account_risk_halt"
    assert sent[0]["severity"] == "critical"
    assert risk.snapshot() == before


def test_account_risk_alert_dispatch_rejects_invalid_dispatcher(tmp_path):
    service, _, _ = make_store_backed_service(tmp_path)
    with pytest.raises(ValueError, match="dispatcher必须提供dispatch方法"):
        service.dispatch_account_risk_alerts(object())


def test_account_risk_halt_alert_sink_failure_does_not_change_account_state(tmp_path):
    service, trader, _ = make_store_backed_service(tmp_path)
    trader.account_risk_manager.daily_attribution_complete = False
    trader.account_risk_manager.daily_halted = True
    trader.account_risk_manager.halt_reason = "跨日持仓盯市间隔超过5分钟，日内盈亏归属不完整，暂停新开仓"
    before = trader.account_risk_manager.snapshot()

    def fail_sink(_event):
        raise OSError("notification sink unavailable")

    with pytest.raises(OSError, match="notification sink unavailable"):
        service.dispatch_account_risk_alerts(
            MarketAlertDispatcher(fail_sink, cooldown_seconds=0)
        )

    assert trader.account_risk_manager.snapshot() == before
    assert trader.position is None



def _register_alert_test_order(service, order_id, *, created_at=None):
    timestamp = time.time() if created_at is None else created_at
    intent = {
        "intent_type": "OPEN",
        "symbol": "BTCUSDT",
        "side": "long",
        "quantity": 0.01,
        "stop_loss": 95.0,
        "take_profit": 110.0,
        "is_altcoin": False,
        "short_approved": False,
    }
    return service.order_state_store.register_order_with_intent(
        order_id,
        "BTCUSDT",
        "BUY",
        0.01,
        account_key=service.account_key,
        intent=intent,
        created_at=timestamp,
    )


def test_order_execution_alerts_report_rejected_and_expired_orders(monkeypatch):
    service, _ = make_service(monkeypatch)
    service.account_key = "test-order-alert-terminal"
    rejected = _register_alert_test_order(service, "rejected-order")
    service.order_state_store.apply_event(
        rejected.order_id,
        event_id="rejected-order-event",
        status="REJECTED",
        rejection_reason="paper execution rejected",
        expected_version=rejected.version,
        account_key=service.account_key,
    )
    expired = _register_alert_test_order(service, "expired-order")
    service.order_state_store.apply_event(
        expired.order_id,
        event_id="expired-order-event",
        status="EXPIRED",
        expected_version=expired.version,
        account_key=service.account_key,
    )
    sent = []

    results = service.dispatch_order_execution_alerts(
        MarketAlertDispatcher(sent.append, cooldown_seconds=0)
    )

    assert len(results) == 2
    assert {event["category"] for event in sent} == {
        "paper_order_rejected",
        "paper_order_expired",
    }
    assert all(event["severity"] == "critical" for event in sent)
    rejected_event = next(
        event for event in sent if event["category"] == "paper_order_rejected"
    )
    assert rejected_event["details"]["rejection_reason"] == "paper execution rejected"


def test_order_execution_alerts_report_stale_pending_orders_read_only(monkeypatch):
    service, _ = make_service(monkeypatch)
    service.account_key = "test-order-alert-stale"
    now = time.time()
    order = _register_alert_test_order(
        service, "stale-order", created_at=now - 120,
    )
    before = service.order_state_store.get_order(order.order_id)
    sent = []

    service.dispatch_order_execution_alerts(
        MarketAlertDispatcher(sent.append, cooldown_seconds=0),
        now=now,
        max_pending_seconds=60,
    )

    after = service.order_state_store.get_order(order.order_id)
    assert len(sent) == 1
    assert sent[0]["category"] == "paper_order_stale"
    assert sent[0]["details"]["order_id"] == "stale-order"
    assert sent[0]["details"]["age_seconds"] >= 120
    assert after == before


def test_order_execution_alerts_ignore_fresh_and_filled_orders(monkeypatch):
    service, _ = make_service(monkeypatch)
    service.account_key = "test-order-alert-fresh-filled"
    filled = _register_alert_test_order(service, "filled-order")
    service.order_state_store.apply_event(
        filled.order_id,
        event_id="filled-order-event",
        status="SUBMITTED",
        expected_version=filled.version,
        account_key=service.account_key,
    )
    submitted = service.order_state_store.get_order(filled.order_id)
    service.order_state_store.apply_event(
        filled.order_id,
        event_id="filled-order-filled-event",
        status="FILLED",
        filled_quantity=submitted.quantity,
        average_fill_price=100.0,
        expected_version=submitted.version,
        account_key=service.account_key,
    )
    _register_alert_test_order(service, "fresh-order")
    sent = []

    service.dispatch_order_execution_alerts(
        MarketAlertDispatcher(sent.append, cooldown_seconds=0),
        now=time.time(),
        max_pending_seconds=60,
    )

    assert sent == []


def test_order_execution_alerts_validate_inputs_and_dispatcher(monkeypatch):
    service, _ = make_service(monkeypatch)
    service.account_key = "test-order-alert-validation"
    with pytest.raises(ValueError, match="dispatcher必须提供dispatch方法"):
        service.dispatch_order_execution_alerts(object())
    with pytest.raises(ValueError, match="max_pending_seconds"):
        service.dispatch_order_execution_alerts(
            MarketAlertDispatcher(lambda event: None),
            max_pending_seconds=0,
        )
    with pytest.raises(ValueError, match="now必须"):
        service.dispatch_order_execution_alerts(
            MarketAlertDispatcher(lambda event: None),
            now=float("nan"),
        )



def test_service_market_event_filter_blocks_before_fetching_execution_quotes(monkeypatch):
    now_ms = int(time.time() * 1000)
    event_filter = MarketEventRiskFilter(clock=lambda: now_ms)
    event_filter.replace_events(
        [{
            "event_id": "exchange-market-halt",
            "event_type": "exchange_announcement",
            "severity": "critical",
            "title": "交易所重大系统公告",
            "start_time_ms": now_ms - 60_000,
            "end_time_ms": now_ms + 60_000,
            "symbols": [],
            "market_wide": True,
            "source": "test-feed",
        }],
        updated_at_ms=now_ms,
    )
    calls = []
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: calls.append("price"),
        order_book_source=lambda symbol: calls.append("book"),
        market_event_filter=event_filter,
    )

    result = service.evaluate_symbol("BTCUSDT", execute=True)

    assert result["status"] == "hold"
    assert "高影响市场事件风险窗口" in result["reasons"][0]
    assert calls == []
    assert trader.position is None



def test_service_blocks_cross_source_basis_deviation_before_order_book(monkeypatch):
    now_ms = int(time.time() * 1000)
    calls = []
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: {
            "status": "success",
            "symbol": symbol,
            "price": 120,
            "timestamp": now_ms,
        },
        spot_price_source=lambda symbol: {
            "status": "success",
            "symbol": symbol,
            "price": 100,
            "timestamp_ms": now_ms,
        },
        order_book_source=lambda symbol: calls.append("order_book"),
        account_key=f"cross-source-{time.time_ns()}",
    )

    result = service.evaluate_symbol("BTCUSDT", execute=True)

    assert result["status"] == "rejected"
    assert result["stage"] == "cross_source"
    assert "基差偏离" in result["reason"]
    assert calls == []
    assert trader.position is None


def test_service_rejects_aligned_spot_quote_without_source_timestamp(monkeypatch):
    now_ms = int(time.time() * 1000)
    calls = []
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: {
            "status": "success",
            "symbol": symbol,
            "price": 100,
            "timestamp": now_ms,
        },
        # Matching prices must not make a timestamp-less source trustworthy.
        spot_price_source=lambda symbol: {
            "status": "success",
            "symbol": symbol,
            "price": 100,
        },
        order_book_source=lambda symbol: calls.append("order_book"),
        account_key=f"cross-source-missing-time-{time.time_ns()}",
    )

    result = service.evaluate_symbol("BTCUSDT", execute=True)

    assert result["status"] == "rejected"
    assert result["stage"] == "cross_source"
    assert "时间戳无效" in result["reason"]
    assert calls == []
    assert trader.position is None



def test_service_fails_closed_when_optional_spot_source_fails(monkeypatch):
    service, trader = make_service(
        monkeypatch,
        spot_price_source=lambda symbol: {
            "status": "error",
            "symbol": symbol,
            "message": "spot source unavailable",
        },
        account_key=f"cross-source-{time.time_ns()}",
    )

    result = service.evaluate_symbol("BTCUSDT", execute=True)

    assert result["status"] == "rejected"
    assert result["stage"] == "cross_source"
    assert "spot source unavailable" in result["reason"]
    assert trader.position is None


def test_service_blocks_new_paper_entry_during_extreme_market_stress(monkeypatch):
    calls = []
    service, trader = make_service(
        monkeypatch,
        price_source=lambda symbol: calls.append(symbol),
    )
    extreme = make_trending_klines()
    extreme[-1]["high"] = extreme[-1]["close"] * 1.25
    monkeypatch.setattr(
        service.kline_provider,
        "fetch_and_cache",
        lambda **kwargs: {
            "status": "success",
            "symbol": kwargs["symbol"],
            "data": extreme,
        },
    )
    monkeypatch.setattr(
        service.trading_engine,
        "analyze",
        lambda **kwargs: {"status": "success", "decision": "LONG"},
    )

    result = service.evaluate_symbol("BTCUSDT", execute=True)

    assert result["status"] == "rejected"
    assert result["stage"] == "market_stress"
    assert "extreme_candle_range" in result["market_stress"]["breaches"]
    assert calls == []
    assert trader.position is None



def test_execution_readiness_blocks_when_unified_cash_flow_order_reference_is_missing(
    monkeypatch, tmp_path,
):
    from backend.trading.unified_portfolio_ledger import UnifiedPaperPortfolioLedger

    store = PaperOrderStateStore(tmp_path / "paper-orders.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="paper-main",
    )
    engine = TradingEngine(
        paper_trader=trader,
        min_risk_reward_ratio=0.1,
        min_altcoin_risk_reward_ratio=0.1,
    )
    ledger = UnifiedPaperPortfolioLedger(tmp_path / "portfolio.sqlite3")
    ledger.apply_cash_flow(
        "orphan-paper-fee", asset_class="crypto", currency="USDT",
        amount="-0.1", flow_type="trading_fee", reference_id="orphan-execution",
        order_id="missing-paper-order",
    )
    service = PaperTradingService(
        trading_engine=engine,
        order_state_store=store,
        account_key="paper-main",
        unified_portfolio_ledger=ledger,
    )

    readiness = service.get_execution_readiness()

    assert readiness["status"] == "reconciliation_required"
    assert "禁止新开仓" in readiness["reason"]
    assert readiness["paper_reference_audit"]["new_entries_allowed"] is False


def test_execution_readiness_rejects_unified_ledger_without_persistent_shared_store(
    monkeypatch, tmp_path,
):
    from backend.trading.unified_portfolio_ledger import UnifiedPaperPortfolioLedger

    trader = PaperTrader(initial_balance=200, fee_rate=0, slippage_rate=0)
    engine = TradingEngine(
        paper_trader=trader,
        min_risk_reward_ratio=0.1,
        min_altcoin_risk_reward_ratio=0.1,
    )
    ledger = UnifiedPaperPortfolioLedger(tmp_path / "portfolio.sqlite3")
    service = PaperTradingService(
        trading_engine=engine,
        unified_portfolio_ledger=ledger,
    )

    readiness = service.get_execution_readiness()

    assert readiness["status"] == "reconciliation_required"



def test_execution_readiness_stays_closed_until_atomic_position_registry_is_integrated(
    monkeypatch, tmp_path,
):
    from backend.trading.unified_portfolio_ledger import UnifiedPaperPortfolioLedger

    database = tmp_path / "shared-paper.sqlite3"
    store = PaperOrderStateStore(database)
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="paper-main",
    )
    engine = TradingEngine(
        paper_trader=trader,
        min_risk_reward_ratio=0.1,
        min_altcoin_risk_reward_ratio=0.1,
    )
    ledger = UnifiedPaperPortfolioLedger(database, account_id="paper-main")
    service = PaperTradingService(
        trading_engine=engine,
        order_state_store=store,
        account_key="paper-main",
        unified_portfolio_ledger=ledger,
    )

    readiness = service.get_execution_readiness()

    assert readiness["status"] == "reconciliation_required"
    audit = readiness["paper_reference_audit"]
    assert audit["same_database_file"] is True
    assert audit["account_identity_matches"] is True
    assert audit["atomic_strategy_position_integration"] is False
    assert audit["new_entries_allowed"] is False
    assert any(
        issue["code"] == "atomic_strategy_position_integration_missing"
        for issue in audit["integration_issues"]
    )



def test_open_v2_notional_evidence_uses_arrival_mid_and_exact_decimal():
    decision_ms = 1_800_000_000_000
    context = {
        "decision_timestamp": decision_ms / 1000,
        "decision_timestamp_unit": "s",
        "arrival_mid_price": 123.456789,
        "market_regime": "trend",
        "market_regime_version": "v3",
        "orderbook_snapshot_timestamp": decision_ms - 125,
        "orderbook_snapshot_timestamp_unit": "ms",
        "orderbook_snapshot_age_ms": 125,
        "spread_bps": 1.25,
        "bid_depth_usdt": 10000.5,
        "ask_depth_usdt": 9000.25,
        "decision_context_version": 1,
    }
    def metadata(symbol):
        return {
            "status": "success",
            "symbol": symbol,
            "data": [{
                "source": "binance_live_exchange_info_verified",
                "symbol": symbol,
                "quoteAsset": "USDT",
                "status": "TRADING",
                "contractType": "PERPETUAL",
                "verified_at_ms": decision_ms,
            }],
        }

    result = _build_open_v2_notional_evidence(
        "BTCUSDT", 0.125, context, metadata, max_book_age_ms=5000,
    )

    assert result["intent_schema_version"] == 2
    assert result["target_notional_quote"] == "15.432098625"
    assert result["notional_reference_price"] == "123.456789"
    assert result["notional_reference_timestamp_ms"] == decision_ms


@pytest.mark.parametrize("bad_context", [
    {"decision_timestamp": None},
    {"arrival_mid_price": float("nan")},
    {"arrival_mid_price": 0},
    {"orderbook_snapshot_age_ms": 9000},
    {"market_regime": ""},
    {"market_regime_version": ""},
    {"decision_context_version": True},
])
def test_open_v2_notional_evidence_rejects_missing_or_invalid_market_context(bad_context):
    context = {
        "decision_timestamp": 1_800_000_000,
        "decision_timestamp_unit": "s",
        "arrival_mid_price": 100.0,
        "market_regime": "trend",
        "market_regime_version": "v1",
        "orderbook_snapshot_timestamp": 1_799_999_999_900,
        "orderbook_snapshot_timestamp_unit": "ms",
        "orderbook_snapshot_age_ms": 100,
        "spread_bps": 1.0,
        "bid_depth_usdt": 1000.0,
        "ask_depth_usdt": 1000.0,
        "decision_context_version": 1,
    }
    context.update(bad_context)
    def source(symbol):
        return {
            "status": "success", "symbol": symbol,
            "data": [{
                "source": "binance_live_exchange_info_verified",
                "symbol": symbol, "quoteAsset": "USDT",
                "status": "TRADING", "contractType": "PERPETUAL",
            }],
        }

    with pytest.raises(ValueError):
        _build_open_v2_notional_evidence(
            "BTCUSDT", 0.1, context, source, max_book_age_ms=5000,
        )


@pytest.mark.parametrize("metadata", [
    None,
    {"status": "error", "data": []},
    {"status": "success", "symbol": "ETHUSDT", "data": []},
    {"status": "success", "symbol": "BTCUSDT", "data": [{
        "source": "caller_supplied",
        "symbol": "BTCUSDT", "quoteAsset": "USDT",
        "status": "TRADING", "contractType": "PERPETUAL",
    }]},
    {"status": "success", "symbol": "BTCUSDT", "data": [{
        "source": "binance_live_exchange_info_verified",
        "symbol": "BTCUSDT", "quoteAsset": "USDC",
        "status": "TRADING", "contractType": "PERPETUAL",
    }]},
    {"status": "success", "symbol": "BTCUSDT", "data": [{
        "source": "binance_live_exchange_info_verified",
        "symbol": "BTCUSDT", "quoteAsset": "USDT",
        "status": "BREAK", "contractType": "PERPETUAL",
    }]},
])
def test_open_v2_notional_evidence_fails_closed_on_unverified_contract_metadata(metadata):
    context = {
        "decision_timestamp": 1_800_000_000,
        "decision_timestamp_unit": "s",
        "arrival_mid_price": 100.0,
        "market_regime": "trend",
        "market_regime_version": "v1",
        "orderbook_snapshot_timestamp": 1_799_999_999_900,
        "orderbook_snapshot_timestamp_unit": "ms",
        "orderbook_snapshot_age_ms": 100,
        "spread_bps": 1.0,
        "bid_depth_usdt": 1000.0,
        "ask_depth_usdt": 1000.0,
        "decision_context_version": 1,
    }
    def source(symbol):
        return metadata

    with pytest.raises(ValueError):
        _build_open_v2_notional_evidence(
            "BTCUSDT", 0.1, context, source, max_book_age_ms=5000,
        )



def test_open_v2_metadata_failure_rejects_before_order_or_position_registration(monkeypatch):
    service, trader = make_service(
        monkeypatch,
        contract_metadata_source=lambda symbol: {
            "status": "error",
            "symbol": symbol,
            "data": [],
            "message": "exchangeInfo unavailable",
        },
    )

    result = service.evaluate_symbol("BTCUSDT", execute=True)

    assert result["status"] == "rejected"
    assert trader.position is None
    assert service.order_state_store.list_orders() == []
