import os
import sqlite3

import pytest

from backend.trading.paper_order_state import PaperOrderStateStore
from backend.trading.paper_trader import PaperTrader


def make_trader(tmp_path, **kwargs):
    store = PaperOrderStateStore(tmp_path / "paper.sqlite3")
    trader = PaperTrader(
        initial_balance=200,
        state_store=store,
        account_key="partial-open",
        fee_rate=0.001,
        slippage_rate=0.001,
        **kwargs,
    )
    return store, trader


def submit_order(store, order_id="open-partial", quantity=0.2):
    store.register_order_with_intent(
        order_id, "BTCUSDT", "BUY", quantity,
        account_key="partial-open",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": quantity, "stop_loss": 95, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=1,
    )
    return store.apply_event(
        order_id,
        event_id=f"{order_id}:submitted",
        status="SUBMITTED",
        expected_version=0,
        event_time=2,
    )


def fill(trader, *, order_id="open-partial", qty=0.05, price=100, version=1, event_id="fill-1", event_time=3):
    return trader.apply_partial_open_fill(
        order_id,
        qty,
        price,
        expected_order_version=version,
        event_id=event_id,
        stop_loss=95,
        event_time=event_time,
    )


def test_partial_open_fills_accumulate_actual_quantity_weighted_price_and_fees(tmp_path):
    store, trader = make_trader(tmp_path)
    submit_order(store)

    first = fill(trader)
    assert first["status"] == "partially_filled"
    assert first["order"].filled_quantity == pytest.approx(0.05)
    assert trader.position.quantity == pytest.approx(0.05)
    assert trader.position.entry_price == pytest.approx(100.1)
    assert trader.balance == pytest.approx(200 - 100.1 * 0.05 * 0.001)

    second = fill(
        trader,
        qty=0.05,
        price=102,
        version=2,
        event_id="fill-2",
        event_time=4,
    )
    expected_second_execution = 102 * 1.001
    expected_average = (100.1 * 0.05 + expected_second_execution * 0.05) / 0.1
    expected_fees = (100.1 * 0.05 + expected_second_execution * 0.05) * 0.001
    assert second["order"].filled_quantity == pytest.approx(0.1)
    assert second["order"].average_fill_price == pytest.approx(expected_average)
    assert trader.position.quantity == pytest.approx(0.1)
    assert trader.position.entry_price == pytest.approx(expected_average)
    assert trader.position.entry_fee == pytest.approx(expected_fees)
    assert trader.balance == pytest.approx(200 - expected_fees)
    assert trader.position.entry_order_id == "open-partial"


def test_partial_open_fill_replay_after_restart_does_not_double_count(tmp_path):
    store, trader = make_trader(tmp_path)
    submit_order(store)
    fill(trader, qty=0.05, price=100, version=1, event_id="crash-fill", event_time=3)

    recovered = PaperTrader(
        initial_balance=200,
        state_store=store,
        account_key="partial-open",
        fee_rate=0.001,
        slippage_rate=0.001,
    )
    before_balance = recovered.balance
    before_quantity = recovered.position.quantity
    replay = fill(
        recovered,
        qty=0.05,
        price=100,
        version=1,
        event_id="crash-fill",
        event_time=4,
    )
    assert replay["status"] == "duplicate"
    assert recovered.balance == pytest.approx(before_balance)
    assert recovered.position.quantity == pytest.approx(before_quantity)
    assert store.get_order("open-partial").filled_quantity == pytest.approx(0.05)


def test_partial_open_fill_database_failure_keeps_memory_unchanged(tmp_path, monkeypatch):
    store, trader = make_trader(tmp_path)
    submit_order(store)

    def fail(*args, **kwargs):
        raise RuntimeError("simulated sqlite failure")

    monkeypatch.setattr(store, "commit_account_partial_fill", fail)
    with pytest.raises(RuntimeError, match="SQLite事务提交失败"):
        fill(trader)
    assert trader.balance == pytest.approx(200)
    assert trader.position is None
    order = store.get_order("open-partial")
    assert order.status == "SUBMITTED"
    assert order.filled_quantity == 0


def test_partial_open_fill_rejects_overfill_and_unrelated_existing_position(tmp_path):
    store, trader = make_trader(tmp_path)
    submit_order(store, quantity=0.05)
    with pytest.raises(ValueError, match="超过订单剩余数量"):
        fill(trader, qty=0.06)

    # 活动开仓订单期间，直接绕过服务的开仓快照写入也必须被拒绝。
    with pytest.raises(RuntimeError, match="未终结订单"):
        trader.open_position(
            symbol="ETHUSDT",
            side="long",
            quantity=0.01,
            entry_price=100,
            stop_loss=95,
        )

    # 再模拟一个不属于当前订单的既有持仓，验证订单绑定检查仍生效。
    other = PaperTrader(
        initial_balance=200, fee_rate=0.001, slippage_rate=0.001,
    )
    other.open_position(
        symbol="ETHUSDT", side="long", quantity=0.01,
        entry_price=100, stop_loss=95,
    )
    trader.position = other.position
    with pytest.raises(ValueError, match="不属于该开仓订单"):
        fill(trader, qty=0.01)


def test_concurrent_duplicate_partial_fill_reconciles_both_worker_snapshots(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    store, first_trader = make_trader(tmp_path)
    submit_order(store)
    second_store = PaperOrderStateStore(tmp_path / "paper.sqlite3")
    second_trader = PaperTrader(
        initial_balance=200,
        state_store=second_store,
        account_key="partial-open",
        fee_rate=0.001,
        slippage_rate=0.001,
    )
    barrier = threading.Barrier(2)
    original = store.get_fill_event_replay

    def synchronized_replay(*args, **kwargs):
        result = original(*args, **kwargs)
        barrier.wait(timeout=5)
        return result

    monkeypatch.setattr(store, "get_fill_event_replay", synchronized_replay)
    monkeypatch.setattr(second_store, "get_fill_event_replay", synchronized_replay)

    def apply(trader):
        return fill(
            trader,
            qty=0.05,
            price=100,
            version=1,
            event_id="same-concurrent-fill",
            event_time=3,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(apply, (first_trader, second_trader)))

    assert sorted(result["status"] for result in results) == [
        "duplicate", "partially_filled"
    ]
    persisted = store.load_account_snapshot("partial-open")
    assert persisted["state"]["position"]["quantity"] == pytest.approx(0.05)
    assert store.get_order("open-partial").filled_quantity == pytest.approx(0.05)
    assert first_trader.position.quantity == pytest.approx(0.05)
    assert second_trader.position.quantity == pytest.approx(0.05)
    assert first_trader.balance == pytest.approx(second_trader.balance)
    assert first_trader.balance == pytest.approx(persisted["state"]["balance"])


def test_concurrent_distinct_partial_fills_with_same_versions_fail_closed(tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    store, first_trader = make_trader(tmp_path)
    submit_order(store)
    second_store = PaperOrderStateStore(tmp_path / "paper.sqlite3")
    second_trader = PaperTrader(
        initial_balance=200,
        state_store=second_store,
        account_key="partial-open",
        fee_rate=0.001,
        slippage_rate=0.001,
    )
    barrier = threading.Barrier(2)
    original_first = store.get_fill_event_replay
    original_second = second_store.get_fill_event_replay

    def synchronized(original):
        def check(*args, **kwargs):
            result = original(*args, **kwargs)
            barrier.wait(timeout=5)
            return result
        return check

    monkeypatch.setattr(store, "get_fill_event_replay", synchronized(original_first))
    monkeypatch.setattr(second_store, "get_fill_event_replay", synchronized(original_second))

    def apply(trader, event_id):
        try:
            return fill(
                trader, qty=0.05, price=100, version=1,
                event_id=event_id, event_time=3,
            )
        except RuntimeError as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda pair: apply(*pair),
            ((first_trader, "concurrent-fill-a"), (second_trader, "concurrent-fill-b")),
        ))

    successes = [item for item in results if isinstance(item, dict)]
    conflicts = [item for item in results if isinstance(item, RuntimeError)]
    assert len(successes) == 1
    assert len(conflicts) == 1
    assert "版本冲突" in str(conflicts[0])
    persisted = store.load_account_snapshot("partial-open")
    assert persisted["state"]["position"]["quantity"] == pytest.approx(0.05)
    assert store.get_order("open-partial").filled_quantity == pytest.approx(0.05)
    assert sorted([
        first_trader.position.quantity if first_trader.position else 0,
        second_trader.position.quantity if second_trader.position else 0,
    ]) == pytest.approx([0, 0.05])



def test_partial_fill_commit_then_process_crash_recovers_from_sqlite(tmp_path, monkeypatch):
    store, trader = make_trader(tmp_path)
    submit_order(store)
    original_commit = store.commit_account_partial_fill

    def commit_then_crash(*args, **kwargs):
        original_commit(*args, **kwargs)
        raise RuntimeError("simulated process death after sqlite commit")

    monkeypatch.setattr(store, "commit_account_partial_fill", commit_then_crash)
    with pytest.raises(RuntimeError, match="SQLite事务提交失败"):
        fill(trader, qty=0.05, price=100, version=1, event_id="commit-before-crash")

    # The process-local object never applied the fill, but SQLite committed it.
    assert trader.balance == pytest.approx(200)
    assert trader.position is None
    persisted = store.load_account_snapshot("partial-open")
    assert persisted["state"]["position"]["quantity"] == pytest.approx(0.05)
    assert store.get_order("open-partial").filled_quantity == pytest.approx(0.05)

    recovered = PaperTrader(
        initial_balance=200, state_store=PaperOrderStateStore(tmp_path / "paper.sqlite3"),
        account_key="partial-open", fee_rate=0.001, slippage_rate=0.001,
    )
    assert recovered.position.quantity == pytest.approx(0.05)
    assert recovered.balance == pytest.approx(persisted["state"]["balance"])

    # A replay on the stale worker must reconcile, not apply the fill twice.
    monkeypatch.setattr(store, "commit_account_partial_fill", original_commit)
    replay = fill(
        trader, qty=0.05, price=100, version=1,
        event_id="commit-before-crash", event_time=4,
    )
    assert replay["status"] == "duplicate"
    assert trader.position.quantity == pytest.approx(0.05)
    assert trader.balance == pytest.approx(recovered.balance)
    assert store.get_order("open-partial").filled_quantity == pytest.approx(0.05)



def test_partial_fill_sqlite_abort_before_commit_rolls_back_snapshot_and_order(tmp_path):
    import sqlite3

    store, trader = make_trader(tmp_path)
    submit_order(store)
    with store._connect() as db:
        db.execute("""
            CREATE TRIGGER abort_selected_fill_event
            BEFORE INSERT ON paper_order_events
            WHEN NEW.event_id = 'rollback-before-commit'
            BEGIN
                SELECT RAISE(ABORT, 'simulated failure before transaction commit');
            END
        """)

    with pytest.raises(RuntimeError, match="SQLite事务提交失败"):
        fill(
            trader, qty=0.05, price=100, version=1,
            event_id="rollback-before-commit",
        )

    persisted = store.load_account_snapshot("partial-open")
    order = store.get_order("open-partial")
    assert persisted["version"] == 1
    assert persisted["state"]["balance"] == pytest.approx(200)
    assert persisted["state"]["position"] is None
    assert order.status == "SUBMITTED"
    assert order.version == 1
    assert order.filled_quantity == 0
    assert trader.balance == pytest.approx(200)
    assert trader.position is None
    with store._connect() as db:
        db.execute("DROP TRIGGER abort_selected_fill_event")


def test_partial_open_fill_read_only_filesystem_fails_closed(tmp_path):
    database = tmp_path / "paper.sqlite3"
    store = PaperOrderStateStore(database)
    trader = PaperTrader(
        initial_balance=200, state_store=store,
        account_key="partial-open", fee_rate=0.001, slippage_rate=0.001,
    )
    submit_order(store)
    with sqlite3.connect(database) as db:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.execute("PRAGMA journal_mode=DELETE")

    before_balance = trader.balance
    before_position = trader.position
    database.chmod(0o400)
    tmp_path.chmod(0o500)
    try:
        with pytest.raises(RuntimeError, match="SQLite事务提交失败"):
            fill(trader, event_id="readonly-filesystem-fill")
        assert trader.balance == pytest.approx(before_balance)
        assert trader.position is before_position
        order = store.get_order("open-partial")
        assert order.status == "SUBMITTED"
        assert order.filled_quantity == 0
    finally:
        tmp_path.chmod(0o700)
        database.chmod(0o600)


def test_partial_open_after_loss_checks_full_order_risk_and_persists_cap(tmp_path):
    store, trader = make_trader(tmp_path)
    trader.account_risk_manager.can_open(trader.balance)
    trader.account_risk_manager.consecutive_losses = 1
    trader.account_risk_manager.last_approved_trade_risk = 2.0
    submit_order(store, quantity=0.2)

    first = fill(trader, qty=0.05, price=100, version=1, event_id="risk-fill-1")
    assert first["status"] == "partially_filled"
    approved_cap = trader.account_risk_manager.last_approved_trade_risk
    assert approved_cap is not None
    assert approved_cap < 2.0

    second = fill(trader, qty=0.05, price=100, version=2, event_id="risk-fill-2")
    assert second["status"] == "partially_filled"
    assert trader.account_risk_manager.last_approved_trade_risk == pytest.approx(approved_cap)


def test_partial_open_after_loss_rejects_full_order_risk_escalation(tmp_path):
    store, trader = make_trader(tmp_path)
    trader.account_risk_manager.can_open(trader.balance)
    trader.account_risk_manager.consecutive_losses = 1
    trader.account_risk_manager.last_approved_trade_risk = 0.2
    submit_order(store, quantity=0.2)

    with pytest.raises(ValueError, match="post_loss_risk_escalation_forbidden"):
        fill(trader, qty=0.05, price=100, version=1, event_id="risk-reject")
    assert trader.position is None
    assert store.get_order("open-partial").filled_quantity == 0
    assert trader.account_risk_manager.last_approved_trade_risk == pytest.approx(0.2)


def test_partial_open_fill_cannot_exceed_persisted_approved_order_risk(tmp_path):
    store, trader = make_trader(tmp_path)
    submit_order(store, quantity=0.2)
    fill(trader, qty=0.05, price=100, version=1, event_id="cap-fill-1")
    approved_cap = trader.account_risk_manager.last_approved_trade_risk
    with pytest.raises(ValueError, match="超过已批准订单风险预算"):
        fill(
            trader, qty=0.05, price=130, version=2,
            event_id="cap-fill-2",
        )
    assert trader.position.quantity == pytest.approx(0.05)
    assert trader.account_risk_manager.last_approved_trade_risk == pytest.approx(approved_cap)
