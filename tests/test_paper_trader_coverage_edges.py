import math

import pytest

from backend.trading.paper_order_state import PaperOrderStateStore
from backend.trading.paper_trader import PaperTrader


@pytest.mark.parametrize(
    "kwargs",
    [
        {"fee_rate": float("nan")},
        {"slippage_rate": float("nan")},
        {"state_store": object(), "state_file": "paper.json"},
        {"state_store": object()},
        {"state_store": object(), "account_key": ""},
        {"state_store": object(), "account_key": "x" * 129},
    ],
)
def test_paper_trader_rejects_invalid_persistence_and_cost_configuration(kwargs):
    with pytest.raises(ValueError):
        PaperTrader(**kwargs)


def test_persist_state_rejects_non_boolean_bankrupt_flag(tmp_path):
    trader = PaperTrader(state_file=tmp_path / "paper.json")
    with pytest.raises(ValueError, match="破产标记必须是布尔值"):
        trader._persist_state(bankrupt=1)


def test_persist_state_rejects_mixed_close_registration_and_settlement(tmp_path):
    store = PaperOrderStateStore(tmp_path / "registration.sqlite3")
    trader = PaperTrader(state_store=store)
    with pytest.raises(ValueError, match="不能与其他订单结算参数混用"):
        trader._persist_state(
            paper_order_registration={},
            paper_order_id="close-order",
        )


def test_persist_state_rejects_non_mapping_close_registration(tmp_path):
    store = PaperOrderStateStore(tmp_path / "registration-type.sqlite3")
    trader = PaperTrader(state_store=store)
    with pytest.raises(ValueError, match="平仓订单注册参数无效"):
        trader._persist_state(paper_order_registration=[])


def test_persist_state_requires_account_scoped_order_lookup(tmp_path, monkeypatch):
    store = PaperOrderStateStore(tmp_path / "scoped-lookup.sqlite3")
    trader = PaperTrader(state_store=store)
    monkeypatch.setattr(store, "get_order_for_account", None)
    with pytest.raises(RuntimeError, match="账户归属核验"):
        trader._persist_state(paper_order_id="missing")


def test_persist_state_rejects_unowned_order_before_commit(tmp_path, monkeypatch):
    store = PaperOrderStateStore(tmp_path / "unowned-order.sqlite3")
    trader = PaperTrader(state_store=store)
    monkeypatch.setattr(store, "get_order_for_account", lambda *_: None)
    with pytest.raises(RuntimeError, match="不属于当前模拟账户"):
        trader._persist_state(paper_order_id="foreign-order")


def test_persist_state_wraps_scoped_lookup_errors(tmp_path, monkeypatch):
    store = PaperOrderStateStore(tmp_path / "lookup-error.sqlite3")

    def fail_lookup(*_args):
        raise OSError("database unavailable")

    monkeypatch.setattr(store, "get_order_for_account", fail_lookup)
    trader = PaperTrader(state_store=store)
    with pytest.raises(RuntimeError, match="账户订单归属核验失败"):
        trader._persist_state(paper_order_id="order")


def test_persist_state_wraps_snapshot_commit_errors(tmp_path, monkeypatch):
    store = PaperOrderStateStore(tmp_path / "commit-error.sqlite3")
    trader = PaperTrader(state_store=store)

    def fail_save(*_args, **_kwargs):
        raise OSError("database unavailable")

    monkeypatch.setattr(store, "save_account_snapshot", fail_save)
    with pytest.raises(RuntimeError, match="SQLite事务提交失败"):
        trader._persist_state()


def test_refresh_from_store_requires_configured_and_existing_snapshot(tmp_path, monkeypatch):
    trader = PaperTrader()
    with pytest.raises(RuntimeError, match="未配置SQLite"):
        trader.refresh_from_store()

    store = PaperOrderStateStore(tmp_path / "refresh.sqlite3")
    persisted = PaperTrader(state_store=store)
    monkeypatch.setattr(store, "load_account_snapshot", lambda _key: None)
    with pytest.raises(RuntimeError, match="快照不存在"):
        persisted.refresh_from_store()


def test_refresh_from_store_restores_authoritative_snapshot(tmp_path):
    store = PaperOrderStateStore(tmp_path / "refresh-valid.sqlite3")
    first = PaperTrader(state_store=store, account_key="refresh")
    first.open_position("BTCUSDT", "long", 0.001, 100, 95)
    second = PaperTrader(state_store=store, account_key="refresh")
    second.balance = 1.0
    refreshed = second.refresh_from_store()
    assert refreshed["account_key"] == "refresh"
    assert refreshed["account_version"] >= 1
    assert second.position is not None
    assert second.balance == pytest.approx(first.balance)


def test_liquidation_equity_handles_cash_long_short_and_invalid_positions():
    trader = PaperTrader(fee_rate=0.001, slippage_rate=0.01)
    assert trader._estimate_liquidation_equity(123.0, None, None) == 123.0
    long_position = trader.open_position(
        "BTCUSDT", "long", 0.001, 100, 90,
    )
    long_equity = trader._estimate_liquidation_equity(
        trader.balance, long_position, 110,
    )
    assert math.isfinite(long_equity)

    short_trader = PaperTrader(
        allow_short=True, fee_rate=0.001, slippage_rate=0.01,
    )
    short_position = short_trader.open_position(
        "BTCUSDT", "short", 0.001, 100, 110, short_approved=True,
    )
    short_equity = short_trader._estimate_liquidation_equity(
        short_trader.balance, short_position, 90,
    )
    assert math.isfinite(short_equity)

    with pytest.raises(ValueError, match="盯市现金余额"):
        trader._estimate_liquidation_equity(float("nan"), None, None)
    with pytest.raises(ValueError, match="盯市价格"):
        trader._estimate_liquidation_equity(trader.balance, long_position, 0)
    long_position.quantity = 0
    with pytest.raises(ValueError, match="盯市持仓数量"):
        trader._estimate_liquidation_equity(trader.balance, long_position, 100)


def test_update_price_ignores_missing_or_unrelated_positions_and_rejects_bad_symbol():
    trader = PaperTrader()
    assert trader.update_price("BTCUSDT", 100) is None
    trader.open_position("BTCUSDT", "long", 0.001, 100, 90)
    with pytest.raises(ValueError, match="币种名称无效"):
        trader.update_price(None, 100)
    assert trader.update_price("ETHUSDT", 100) is None
    assert trader.update_price("BTCUSDT", 95) is None


def test_update_price_rejects_invalid_registered_close_metadata():
    trader = PaperTrader()
    trader.open_position("BTCUSDT", "long", 0.001, 100, 95)
    with pytest.raises(ValueError, match="回调返回无效元数据"):
        trader.update_price(
            "BTCUSDT",
            94,
            order_registered_callback=lambda **_kwargs: {},
        )
    assert trader.position is not None



@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"order_id": None}, "order_id"),
        ({"event_id": " "}, "event_id"),
        ({"fill_quantity": 0}, "增量数量"),
        ({"fill_quantity": float("nan")}, "增量数量"),
        ({"fill_price": 0}, "成交价格"),
        ({"fill_price": float("inf")}, "成交价格"),
        ({"reason": " "}, "平仓原因"),
        ({"event_time": -1}, "事件时间"),
        ({"event_time": float("nan")}, "事件时间"),
    ],
)
def test_partial_close_fill_rejects_invalid_inputs_before_order_lookup(
    tmp_path, kwargs, message
):
    store = PaperOrderStateStore(tmp_path / "partial-close-inputs.sqlite3")
    trader = PaperTrader(state_store=store)
    trader.open_position("BTCUSDT", "long", 0.001, 100, 90)
    arguments = {
        "order_id": "close-order",
        "fill_quantity": 0.0005,
        "fill_price": 110,
        "expected_order_version": 0,
        "event_id": "close-event",
    }
    arguments.update(kwargs)
    with pytest.raises((ValueError, RuntimeError), match=message):
        trader.apply_partial_close_fill(**arguments)


def _partial_close_case(
    tmp_path, *, order_symbol="BTCUSDT", order_side="SELL",
    submit=True, bind=True, account_key="partial-close-edge",
):
    from dataclasses import replace

    store = PaperOrderStateStore(tmp_path / f"{account_key}.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key=account_key,
    )
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    order = store.register_order_with_intent(
        f"{account_key}-order", order_symbol, order_side, 0.1,
        account_key=account_key,
        intent={
            "intent_type": "CLOSE", "symbol": order_symbol, "side": "long",
            "quantity": 0.1, "reason": "manual",
            "position_identity": trader.position.position_id,
        },
    )
    if submit:
        order = store.apply_event(
            order.order_id, event_id=f"{account_key}-submit",
            status="SUBMITTED", expected_version=order.version,
        )
    if bind:
        trader.position = replace(trader.position, close_order_id=order.order_id)
    return trader, store, order


def test_partial_close_fill_rejects_missing_order(tmp_path):
    store = PaperOrderStateStore(tmp_path / "missing-close.sqlite3")
    trader = PaperTrader(state_store=store)
    with pytest.raises(KeyError, match="不存在"):
        trader.apply_partial_close_fill(
            "missing", 0.01, 100, expected_order_version=0,
            event_id="missing-event",
        )


def test_partial_close_fill_rejects_unbound_order(tmp_path):
    trader, _store, order = _partial_close_case(
        tmp_path, bind=False, account_key="unbound-close",
    )
    with pytest.raises(RuntimeError, match="未绑定当前持仓"):
        trader.apply_partial_close_fill(
            order.order_id, 0.01, 110,
            expected_order_version=order.version, event_id="unbound-event",
        )


def test_partial_close_fill_rejects_wrong_symbol(tmp_path):
    trader, _store, order = _partial_close_case(
        tmp_path, order_symbol="ETHUSDT", account_key="wrong-symbol-close",
    )
    with pytest.raises(ValueError, match="交易对"):
        trader.apply_partial_close_fill(
            order.order_id, 0.01, 110,
            expected_order_version=order.version, event_id="wrong-symbol-event",
        )


def test_partial_close_fill_rejects_order_that_is_not_submitted(tmp_path):
    trader, _store, order = _partial_close_case(
        tmp_path, submit=False, account_key="new-close-order",
    )
    with pytest.raises(ValueError, match="状态不允许"):
        trader.apply_partial_close_fill(
            order.order_id, 0.01, 110,
            expected_order_version=order.version, event_id="new-close-event",
        )


def test_partial_close_fill_rejects_order_snapshot_quantity_divergence(tmp_path):
    trader, _store, order = _partial_close_case(
        tmp_path, account_key="diverged-close",
    )
    trader.position.close_order_filled_quantity = 0.01
    with pytest.raises(RuntimeError, match="累计成交量"):
        trader.apply_partial_close_fill(
            order.order_id, 0.01, 110,
            expected_order_version=order.version, event_id="diverged-close-event",
        )


def test_partial_close_fill_rejects_fill_larger_than_remaining_position(tmp_path):
    trader, _store, order = _partial_close_case(
        tmp_path, account_key="oversized-close",
    )
    with pytest.raises(ValueError, match="超过当前剩余持仓"):
        trader.apply_partial_close_fill(
            order.order_id, 0.11, 110,
            expected_order_version=order.version, event_id="oversized-close-event",
        )
