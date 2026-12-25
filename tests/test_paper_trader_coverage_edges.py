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
