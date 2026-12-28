import hashlib
import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from backend.trading.paper_order_state import (
    PaperOrderStateStore,
    _decimal_add_exact,
    _decimal_multiply_exact,
)
from backend.trading.paper_trader import PaperTrader
from backend.risk.unified_portfolio_risk import UnifiedPortfolioRiskManager
from backend.trading.unified_portfolio_ledger import UnifiedPaperPortfolioLedger
from backend.trading.unified_pyramid_ledger import UnifiedPortfolioPyramidLedger




def test_funding_decimal_arithmetic_is_exact_beyond_default_context():
    left = Decimal("123456789012345678901234567890.12345678901234567890")
    right = Decimal("-123456789012345678901234567890.12345678901234567889")
    assert _decimal_add_exact(left, right) == Decimal("0.00000000000000000001")

    product = _decimal_multiply_exact(
        Decimal("12345678901234567890.123456789"),
        Decimal("98765432109876543210.987654321"),
    )
    assert product == Decimal(
        "1219326311370217952261850327336229233322.374638011112635269"
    )


def _funding_account_state(balance, funding_timestamp_ms, cashflow=0.0):
    funding_day = datetime.fromtimestamp(
        funding_timestamp_ms / 1000, tz=timezone.utc
    ).date().isoformat()
    return {
        "balance": balance,
        "account_risk": {
            "current_day": funding_day,
            "day_start_balance": 1000.0,
            "daily_net_pnl": cashflow,
            "consecutive_losses": 1,
            "last_approved_trade_risk": 0.5,
            "daily_halted": False,
            "halt_reason": None,
            "equity_tracking_enabled": True,
            "last_equity": 1000.0 + cashflow,
            "last_equity_timestamp_ms": funding_timestamp_ms,
            "daily_attribution_complete": True,
        },
    }


def _multiprocess_acquire_lease(database_path, owner_id, barrier, result_queue):
    """独立进程同时争抢同一模拟账户租约。"""
    store = PaperOrderStateStore(database_path)
    barrier.wait(timeout=10)
    try:
        result_queue.put((owner_id, store.acquire_account_lease(
            "multiprocess-account", owner_id, ttl_seconds=30,
        )))
    except Exception as error:
        result_queue.put((owner_id, f"ERROR:{type(error).__name__}:{error}"))



def setup_integrated_pyramid_order(tmp_path):
    database_path = tmp_path / "shared-paper-portfolio.sqlite3"
    now_ms = int((time.time() + 5) * 1000)
    event_time = now_ms / 1000
    # The shared database must be initialized with the versioned unified schema first.
    ledger = UnifiedPaperPortfolioLedger(database_path, clock_ms=lambda: now_ms)
    store = PaperOrderStateStore(database_path)
    pyramid = UnifiedPortfolioPyramidLedger(
        ledger, feature_enabled=True,
        risk_manager=UnifiedPortfolioRiskManager(), clock_ms=lambda: now_ms,
    )
    ledger.reserve_cash(
        "base-margin-reserve-event", reservation_id="base-margin-reservation",
        asset_class="crypto", currency="USDT", amount="100",
    )
    pyramid.register_position(
        position_id="base-btc-position", reservation_id="base-margin-reservation",
        risk_position={
            "asset_class": "crypto", "symbol": "BTCUSDT", "side": "long",
            "quote_currency": "USDT", "quote_to_base_rate": 1.0,
            "notional_base": 100.0, "margin_required_base": 100.0,
            "stop_risk_base": 0.5, "gap_stress_loss_base": 0.0,
            "is_altcoin": False, "short_approved": False,
            "fx_rate_fresh": True, "margin_model_ready": True,
            "gap_stress_tested": True, "liquidity_ok": True,
            "margin_coverage_ok": True,
        },
        quantity=1, entry_price=100, mark_price=100, stop_price=99.5,
    )
    pyramid.attest_portfolio_snapshot(
        snapshot_id="integrated-pyramid-snapshot-1",
        expected_position_versions={"base-btc-position": 0},
        now_ms=now_ms,
    )
    store.save_account_snapshot(
        "integrated-pyramid-account", {"balance": 200, "position_qty": 1},
        expected_version=0,
    )
    store.register_order_with_intent(
        "integrated-pyramid-order", "BTCUSDT", "BUY", 0.1,
        account_key="integrated-pyramid-account",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 100.1, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
            "pyramid_add": True, "position_identity": "base-btc-position",
            "pyramid_intent_id": "integrated-pyramid-intent",
        },
        created_at=event_time - 4,
    )
    store.apply_event(
        "integrated-pyramid-order", event_id="integrated-pyramid-submit",
        status="SUBMITTED", event_time=event_time - 2,
    )
    fill = {
        "position_id": "base-btc-position",
        "intent_id": "integrated-pyramid-intent",
        "intent_complete": False,
        "event_id": "integrated-pyramid-fill-1",
        "fill_id": "integrated-pyramid-fill-1",
        "quantity": 0.05, "price": 110, "mark_price": 110,
        "mark_time_ms": now_ms - 100, "proposed_stop_price": 100.1,
        "fee_quote": 0.01, "accrued_costs_quote": 0.1,
        "margin_increment_base": 5.5, "account_equity_base": 200,
        "expected_version": 0,
        "portfolio_snapshot_id": "integrated-pyramid-snapshot-1",
    }
    kwargs = {
        "account_key": "integrated-pyramid-account",
        "account_state": {"balance": 199.99, "position_qty": 1.05},
        "expected_account_version": 1,
        "order_id": "integrated-pyramid-order",
        "expected_order_version": 1,
        "fill_quantity": 0.05, "fill_price": 110,
        "event_id": "integrated-pyramid-fill-1",
        "event_time": event_time,
        "unified_pyramid_ledger": pyramid,
        "unified_pyramid_fill": fill,
    }
    return store, ledger, pyramid, kwargs
def make_store(tmp_path):
    return PaperOrderStateStore(tmp_path / "paper-orders.sqlite3")



def register_account_open_order(
    store, order_id, symbol, quantity, account_key, *,
    side="long", created_at=None, lease_owner_id=None,
):
    """为账户级账本测试注册带完整归属intent的开仓订单。"""
    order_side = "BUY" if side == "long" else "SELL"
    return store.register_order_with_intent(
        order_id, symbol, order_side, quantity,
        account_key=account_key,
        intent={
            "intent_type": "OPEN",
            "symbol": symbol,
            "side": side,
            "quantity": quantity,
            "stop_loss": 90,
            "take_profit": None,
            "is_altcoin": False,
            "short_approved": False,
        },
        created_at=created_at,
        lease_owner_id=lease_owner_id,
    )

def test_verified_final_close_fill_evidence_is_account_scoped_and_complete(tmp_path):
    store = make_store(tmp_path)
    store.register_close_order_with_snapshot(
        "verified-close-order", "BTCUSDT", "SELL", 1.0,
        account_key="verified-close-account",
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "long",
            "quantity": 1.0, "reason": "take_profit",
            "position_identity": "position-verified-1",
        },
        account_state={
            "balance": 200.0,
            "position": {
                "position_id": "position-verified-1", "symbol": "BTCUSDT",
                "side": "long", "close_order_id": "verified-close-order",
                "quantity": 1.0,
            },
        },
        expected_account_version=0,
        created_at=10,
    )
    store.commit_account_fill(
        "verified-close-account",
        {"balance": 201.0, "position": None},
        expected_account_version=1,
        order_id="verified-close-order",
        expected_order_version=1,
        filled_quantity=1.0,
        average_fill_price=101.0,
        event_id="verified-final-close-fill",
        event_time=12,
    )

    evidence = store.get_verified_final_close_fill_evidence(
        "verified-close-account", "BTCUSDT",
        "verified-close-order", "verified-final-close-fill",
    )
    assert evidence["event_id"] == "verified-final-close-fill"
    assert evidence["intent"]["position_identity"] == "position-verified-1"
    assert evidence["fill_time_basis"] == "paper_engine_event_time_seconds"
    assert evidence["fill_quantity"] == pytest.approx(1.0)
    assert evidence["order_status"] == "FILLED"

    with pytest.raises(RuntimeError, match="归属不匹配"):
        store.get_verified_final_close_fill_evidence(
            "another-account", "BTCUSDT",
            "verified-close-order", "verified-final-close-fill",
        )
    with pytest.raises(RuntimeError, match="归属不匹配"):
        store.get_verified_final_close_fill_evidence(
            "verified-close-account", "ETHUSDT",
            "verified-close-order", "verified-final-close-fill",
        )


def test_final_partial_close_fill_uses_remaining_quantity_and_verifies_atomically(tmp_path):
    store = make_store(tmp_path)
    store.register_close_order_with_snapshot(
        "partial-final-close-order", "BTCUSDT", "SELL", 1.0,
        account_key="partial-final-close-account",
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "long",
            "quantity": 1.0, "reason": "manual",
            "position_identity": "position-partial-final-1",
        },
        account_state={
            "balance": 200.0,
            "position": {
                "position_id": "position-partial-final-1", "symbol": "BTCUSDT",
                "side": "long", "close_order_id": "partial-final-close-order",
                "quantity": 1.0, "close_order_filled_quantity": 0.0,
            },
        },
        expected_account_version=0,
        created_at=10,
    )
    first = store.commit_account_partial_fill(
        "partial-final-close-account",
        {"balance": 200.4, "position": {
            "position_id": "position-partial-final-1", "symbol": "BTCUSDT",
            "side": "long", "close_order_id": "partial-final-close-order",
            "quantity": 0.6, "close_order_filled_quantity": 0.4,
        }},
        expected_account_version=1, order_id="partial-final-close-order",
        expected_order_version=1, fill_quantity=0.4, fill_price=101.0,
        event_id="partial-final-close-fill-a", event_time=11,
    )
    assert first["order"].status == "PARTIALLY_FILLED"
    final = store.commit_account_partial_fill(
        "partial-final-close-account", {"balance": 201.0, "position": None},
        expected_account_version=2, order_id="partial-final-close-order",
        expected_order_version=2, fill_quantity=0.6, fill_price=102.0,
        event_id="partial-final-close-fill-b", event_time=12,
    )
    assert final["order"].status == "FILLED"
    evidence = store.get_verified_final_close_fill_evidence(
        "partial-final-close-account", "BTCUSDT",
        "partial-final-close-order", "partial-final-close-fill-b",
    )
    assert evidence["fill_quantity"] == pytest.approx(0.6)
    assert evidence["intent"]["position_identity"] == "position-partial-final-1"


def test_final_partial_close_without_intent_rolls_back_atomic_fill(tmp_path):
    store = make_store(tmp_path)
    store.register_close_order_with_snapshot(
        "missing-intent-close-order", "BTCUSDT", "SELL", 1.0,
        account_key="missing-intent-close-account",
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "long",
            "quantity": 1.0, "reason": "manual",
            "position_identity": "position-missing-intent-1",
        },
        account_state={
            "balance": 200.0,
            "position": {
                "position_id": "position-missing-intent-1", "symbol": "BTCUSDT",
                "side": "long", "close_order_id": "missing-intent-close-order",
                "quantity": 1.0, "close_order_filled_quantity": 0.0,
            },
        },
        expected_account_version=0,
        created_at=10,
    )
    first = store.commit_account_partial_fill(
        "missing-intent-close-account",
        {"balance": 200.4, "position": {
            "position_id": "position-missing-intent-1", "symbol": "BTCUSDT",
            "side": "long", "close_order_id": "missing-intent-close-order",
            "quantity": 0.6, "close_order_filled_quantity": 0.4,
        }},
        expected_account_version=1, order_id="missing-intent-close-order",
        expected_order_version=1, fill_quantity=0.4, fill_price=101.0,
        event_id="missing-intent-close-fill-a", event_time=11,
    )
    assert first["order"].status == "PARTIALLY_FILLED"

    with store._connect() as db:
        db.execute(
            "UPDATE paper_order_intents SET payload_json=? WHERE order_id=? AND account_key=?",
            ('{"intent_type":"OPEN","symbol":"BTCUSDT","side":"long"}',
             "missing-intent-close-order", "missing-intent-close-account"),
        )

    with pytest.raises(RuntimeError, match="缺少有效CLOSE intent"):
        store.commit_account_partial_fill(
            "missing-intent-close-account", {"balance": 201.0, "position": None},
            expected_account_version=2, order_id="missing-intent-close-order",
            expected_order_version=2, fill_quantity=0.6, fill_price=102.0,
            event_id="missing-intent-close-fill-b", event_time=12,
        )

    snapshot = store.load_account_snapshot("missing-intent-close-account")
    assert snapshot["version"] == 2
    assert snapshot["state"]["position"]["position_id"] == "position-missing-intent-1"
    assert snapshot["state"]["position"]["quantity"] == pytest.approx(0.6)
    order = store.get_order_for_account(
        "missing-intent-close-account", "missing-intent-close-order"
    )
    assert order.status == "PARTIALLY_FILLED"
    assert order.filled_quantity == pytest.approx(0.4)
    with store._connect() as db:
        assert db.execute(
            "SELECT COUNT(*) FROM paper_order_events WHERE event_id=?",
            ("missing-intent-close-fill-b",),
        ).fetchone()[0] == 0
        assert db.execute(
            "SELECT COUNT(*) FROM paper_fill_evidence WHERE event_id=?",
            ("missing-intent-close-fill-b",),
        ).fetchone()[0] == 0


def test_final_close_fill_identity_mismatch_rolls_back_atomic_fill(tmp_path):
    store = make_store(tmp_path)
    store.register_close_order_with_snapshot(
        "identity-close-order", "BTCUSDT", "SELL", 1.0,
        account_key="identity-close-account",
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "long",
            "quantity": 1.0, "reason": "manual",
            "position_identity": "position-identity-1",
        },
        account_state={
            "balance": 200.0,
            "position": {
                "position_id": "position-identity-1", "symbol": "BTCUSDT",
                "side": "long", "close_order_id": "identity-close-order",
                "quantity": 1.0,
            },
        },
        expected_account_version=0,
        created_at=10,
    )
    with store._connect() as db:
        db.execute(
            "UPDATE paper_order_intents SET payload_json=? WHERE order_id=?",
            ('{"intent_type":"CLOSE","symbol":"BTCUSDT","side":"long",'
             '"quantity":1.0,"reason":"manual",'
             '"position_identity":"forged-position-identity"}',
             "identity-close-order"),
        )
    with pytest.raises(RuntimeError, match="原持仓身份/数量不匹配"):
        store.commit_account_fill(
            "identity-close-account", {"balance": 201.0, "position": None},
            expected_account_version=1, order_id="identity-close-order",
            expected_order_version=1, filled_quantity=1.0,
            average_fill_price=101.0, event_id="identity-close-fill",
            event_time=12,
        )
    snapshot = store.load_account_snapshot("identity-close-account")
    assert snapshot["version"] == 1
    assert snapshot["state"]["position"]["position_id"] == "position-identity-1"
    order = store.get_order_for_account("identity-close-account", "identity-close-order")
    assert order.status == "SUBMITTED"
    with store._connect() as db:
        assert db.execute(
            "SELECT COUNT(*) FROM paper_order_events WHERE event_id=?",
            ("identity-close-fill",),
        ).fetchone()[0] == 0
        assert db.execute(
            "SELECT COUNT(*) FROM paper_fill_evidence WHERE event_id=?",
            ("identity-close-fill",),
        ).fetchone()[0] == 0


def test_verified_final_close_fill_rejects_filled_order_with_remaining_position(tmp_path):
    store = make_store(tmp_path)
    store.register_close_order_with_snapshot(
        "reduce-close-order", "BTCUSDT", "SELL", 0.5,
        account_key="reduce-close-account",
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.5, "reason": "risk_reduce",
            "position_identity": "position-still-open",
        },
        account_state={
            "balance": 200.0,
            "position": {
                "position_id": "position-still-open", "symbol": "BTCUSDT",
                "side": "long", "close_order_id": "reduce-close-order",
                "quantity": 1.0,
            },
        },
        expected_account_version=0,
        created_at=10,
    )
    store.commit_account_fill(
        "reduce-close-account",
        {"balance": 200.5, "position": {
            "position_id": "position-still-open", "symbol": "BTCUSDT",
            "side": "long", "quantity": 0.5,
        }},
        expected_account_version=1, order_id="reduce-close-order",
        expected_order_version=1, filled_quantity=0.5,
        average_fill_price=101.0, event_id="reduce-close-final-order-fill",
        event_time=12,
    )
    with pytest.raises(RuntimeError, match="不是最终平仓"):
        store.get_verified_final_close_fill_evidence(
            "reduce-close-account", "BTCUSDT",
            "reduce-close-order", "reduce-close-final-order-fill",
        )


def test_verified_final_close_fill_rejects_partial_fill_event(tmp_path):
    store = make_store(tmp_path)
    store.register_close_order_with_snapshot(
        "partial-close-order", "ETHUSDT", "SELL", 1.0,
        account_key="partial-close-account",
        intent={
            "intent_type": "CLOSE", "symbol": "ETHUSDT", "side": "long",
            "quantity": 1.0, "reason": "manual",
            "position_identity": "position-partial-1",
        },
        account_state={
            "balance": 200.0,
            "position": {
                "position_id": "position-partial-1", "symbol": "ETHUSDT",
                "side": "long", "close_order_id": "partial-close-order",
                "quantity": 1.0,
            },
        },
        expected_account_version=0,
        created_at=10,
    )
    store.commit_account_partial_fill(
        "partial-close-account", {"balance": 200.5, "position": {"quantity": 0.5}},
        expected_account_version=1, order_id="partial-close-order",
        expected_order_version=1, fill_quantity=0.5, fill_price=100.0,
        event_id="partial-close-fill", event_time=12,
    )
    with pytest.raises(RuntimeError, match="最终完整平仓成交"):
        store.get_verified_final_close_fill_evidence(
            "partial-close-account", "ETHUSDT",
            "partial-close-order", "partial-close-fill",
        )


def test_order_lifecycle_partial_fill_cancel_and_late_fill(tmp_path):
    store = make_store(tmp_path)
    order = store.register_order("o-1", "BTCUSDT", "BUY", 2, created_at=10)
    assert order.status == "NEW"
    order = store.apply_event("o-1", event_id="e-1", status="SUBMITTED", expected_version=0, event_time=11)
    order = store.apply_event("o-1", event_id="e-2", status="PARTIALLY_FILLED", filled_quantity=0.5, average_fill_price=100, expected_version=1, event_time=12)
    assert order.remaining_quantity == pytest.approx(1.5)
    order = store.apply_event("o-1", event_id="e-3", status="CANCEL_PENDING", expected_version=2, event_time=13)
    order = store.apply_event("o-1", event_id="e-4", status="PARTIALLY_FILLED", filled_quantity=1, average_fill_price=101, expected_version=3, event_time=14)
    order = store.apply_event("o-1", event_id="e-5", status="CANCELLED", expected_version=4, event_time=15)
    assert order.status == "CANCELLED"
    assert order.filled_quantity == pytest.approx(1)
    assert order.remaining_quantity == pytest.approx(1)
    assert order.is_terminal
    assert len(store.list_events("o-1")) == 5


def test_filled_requires_full_quantity_and_terminal_is_immutable(tmp_path):
    store = make_store(tmp_path)
    store.register_order("o-2", "ETHUSDT", "SELL", 3, created_at=1)
    store.apply_event("o-2", event_id="s", status="SUBMITTED", event_time=2)
    with pytest.raises(ValueError, match="等于订单数量"):
        store.apply_event("o-2", event_id="bad-fill", status="FILLED", filled_quantity=2, average_fill_price=10, event_time=3)
    filled = store.apply_event("o-2", event_id="fill", status="FILLED", filled_quantity=3, average_fill_price=10, event_time=3)
    assert filled.status == "FILLED"
    with pytest.raises(ValueError, match="终态"):
        store.apply_event("o-2", event_id="late", status="CANCELLED", event_time=4)


def test_event_idempotency_and_conflicting_reuse(tmp_path):
    store = make_store(tmp_path)
    store.register_order("o-3", "BTCUSDT", "BUY", 1, created_at=1)
    first = store.apply_event("o-3", event_id="submit", status="SUBMITTED", event_time=2)
    replay = store.apply_event("o-3", event_id="submit", status="SUBMITTED", event_time=2)
    assert replay == first
    with pytest.raises(ValueError, match="不同内容"):
        store.apply_event("o-3", event_id="submit", status="CANCELLED", event_time=3)
    assert len(store.list_events("o-3")) == 1


def test_rejects_fill_regression_bad_average_and_invalid_transitions(tmp_path):
    store = make_store(tmp_path)
    store.register_order("o-4", "BTCUSDT", "BUY", 2, created_at=1)
    store.apply_event("o-4", event_id="s", status="SUBMITTED", event_time=2)
    store.apply_event("o-4", event_id="p", status="PARTIALLY_FILLED", filled_quantity=1, average_fill_price=10, event_time=3)
    with pytest.raises(ValueError, match="不能倒退"):
        store.apply_event("o-4", event_id="regress", status="PARTIALLY_FILLED", filled_quantity=0.5, average_fill_price=10, event_time=4)
    with pytest.raises(ValueError, match="数值无效"):
        store.apply_event("o-4", event_id="bad-price", status="FILLED", filled_quantity=2, average_fill_price=0, event_time=4)
    with pytest.raises(ValueError, match="非法订单状态转换"):
        store.apply_event("o-4", event_id="bad-transition", status="NEW", event_time=4)


def test_timeout_expires_and_preserves_partial_fill(tmp_path):
    store = make_store(tmp_path)
    store.register_order("o-5", "BTCUSDT", "BUY", 2, created_at=100)
    store.apply_event("o-5", event_id="s", status="SUBMITTED", event_time=101)
    store.apply_event("o-5", event_id="p", status="PARTIALLY_FILLED", filled_quantity=0.25, average_fill_price=100, event_time=102)
    with pytest.raises(ValueError, match="尚未达到"):
        store.expire_order("o-5", event_id="early", now=110, timeout_seconds=30)
    expired = store.expire_order("o-5", event_id="timeout", now=140, timeout_seconds=30)
    assert expired.status == "EXPIRED"
    assert expired.filled_quantity == pytest.approx(0.25)
    assert expired.remaining_quantity == pytest.approx(1.75)


def test_restart_recovers_state_and_recovery_is_fail_closed(tmp_path):
    path = tmp_path / "persist.sqlite3"
    store = PaperOrderStateStore(path)
    register_account_open_order(
        store, "o-6", "BTCUSDT", 1, "restart-account", created_at=1,
    )
    store.apply_event("o-6", event_id="s", status="SUBMITTED", event_time=2)
    recovered = PaperOrderStateStore(path)
    state = recovered.get_recovery_status("o-6")
    assert state["mode"] == "paper_only"
    assert state["recovery_action"] == "reconcile_before_action"
    assert state["automatic_resubmit_allowed"] is False


def test_recovery_never_auto_submits_new_order_without_valid_intent(tmp_path):
    store = make_store(tmp_path)
    store.register_order("legacy-new", "BTCUSDT", "BUY", 1, created_at=1)
    status = store.get_recovery_status("legacy-new")
    assert status["recovery_action"] == "manual_review"
    assert status["intent_valid"] is False
    assert status["automatic_resubmit_allowed"] is False
    store.apply_event(
        "legacy-new", event_id="legacy-cancel", status="CANCELLED", event_time=2,
    )

    register_account_open_order(
        store, "valid-new", "BTCUSDT", 1, "recovery-account",
        created_at=1,
    )
    valid = store.get_recovery_status("valid-new")
    assert valid["recovery_action"] == "safe_to_submit"
    assert valid["intent_valid"] is True
    assert valid["automatic_resubmit_allowed"] is True


def test_recovery_rejects_duplicate_keys_in_order_intent(tmp_path):
    import hashlib
    import sqlite3

    store = make_store(tmp_path)
    register_account_open_order(
        store, "duplicate-intent", "BTCUSDT", 1,
        "recovery-account", created_at=1,
    )
    with sqlite3.connect(store.database_path) as connection:
        row = connection.execute(
            "SELECT payload_json FROM paper_order_intents WHERE order_id=?",
            ("duplicate-intent",),
        ).fetchone()
        payload = row[0].replace(
            '{"intent_type":',
            '{"intent_type":"OPEN","intent_type":',
            1,
        )
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        connection.execute(
            "UPDATE paper_order_intents SET payload_json=?, payload_hash=? WHERE order_id=?",
            (payload, digest, "duplicate-intent"),
        )
    status = store.get_recovery_status("duplicate-intent")
    assert status["recovery_action"] == "manual_review"
    assert status["intent_valid"] is False
    assert status["automatic_resubmit_allowed"] is False


def test_recovery_rejects_order_intent_mismatch(tmp_path):
    import sqlite3

    store = make_store(tmp_path)
    register_account_open_order(
        store, "mismatched-new", "BTCUSDT", 1, "recovery-account",
        created_at=1,
    )
    with sqlite3.connect(store.database_path) as connection:
        connection.execute(
            "UPDATE paper_orders SET quantity=? WHERE order_id=?",
            (2.0, "mismatched-new"),
        )
    status = store.get_recovery_status("mismatched-new")
    assert status["recovery_action"] == "manual_review"
    assert status["intent_valid"] is False
    assert status["automatic_resubmit_allowed"] is False


def test_order_intent_rejects_integer_outside_numeric_range(tmp_path):
    store = make_store(tmp_path)
    huge = 10 ** 400
    with pytest.raises(ValueError, match="超出安全范围"):
        register_account_open_order(
            store, "oversized-intent", "BTCUSDT", huge,
            "oversized-account", created_at=1,
        )


def test_recovery_rejects_tampered_intent_checksum(tmp_path):
    import sqlite3

    store = make_store(tmp_path)
    register_account_open_order(
        store, "tampered-new", "BTCUSDT", 1, "recovery-account",
        created_at=1,
    )
    with sqlite3.connect(store.database_path) as connection:
        connection.execute(
            "UPDATE paper_order_intents SET payload_json=? WHERE account_key=? AND order_id=?",
            ('{"intent_type":"OPEN","symbol":"BTCUSDT"}', "recovery-account", "tampered-new"),
        )
    status = store.get_recovery_status("tampered-new")
    assert status["recovery_action"] == "manual_review"
    assert status["intent_valid"] is False
    assert status["automatic_resubmit_allowed"] is False


def test_stale_version_is_rejected(tmp_path):
    store = make_store(tmp_path)
    store.register_order("o-7", "BTCUSDT", "BUY", 1, created_at=1)
    store.apply_event("o-7", event_id="s", status="SUBMITTED", event_time=2)
    with pytest.raises(RuntimeError, match="版本冲突"):
        store.apply_event("o-7", event_id="c", status="CANCEL_PENDING", expected_version=0, event_time=3)


def test_only_one_competing_worker_can_advance_same_order(tmp_path):
    path = tmp_path / "race.sqlite3"
    PaperOrderStateStore(path).register_order("o-8", "BTCUSDT", "BUY", 1, created_at=1)
    workers = [PaperOrderStateStore(path), PaperOrderStateStore(path)]
    outcomes = []
    barrier = threading.Barrier(2)

    def submit(index):
        barrier.wait()
        try:
            result = workers[index].apply_event("o-8", event_id=f"submit-{index}", status="SUBMITTED", expected_version=0, event_time=2)
            outcomes.append(result.status)
        except RuntimeError:
            outcomes.append("conflict")

    threads = [threading.Thread(target=submit, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["SUBMITTED", "conflict"]
    assert workers[0].get_order("o-8").version == 1


def test_rejection_requires_reason_and_zero_fill(tmp_path):
    store = make_store(tmp_path)
    store.register_order("o-9", "BTCUSDT", "BUY", 1, created_at=1)
    store.apply_event("o-9", event_id="s", status="SUBMITTED", event_time=2)
    with pytest.raises(ValueError, match="必须记录原因"):
        store.apply_event("o-9", event_id="r1", status="REJECTED", event_time=3)
    rejected = store.apply_event("o-9", event_id="r2", status="REJECTED", rejection_reason="paper risk check failed", event_time=3)
    assert rejected.status == "REJECTED"
    assert rejected.rejection_reason == "paper risk check failed"



def test_list_orders_filters_unresolved_orders_and_is_deterministic(tmp_path):
    store = make_store(tmp_path)
    store.register_order("z-order", "BTCUSDT", "BUY", 1, created_at=2)
    store.register_order("a-order", "ETHUSDT", "SELL", 2, created_at=1)
    store.apply_event("z-order", event_id="zs", status="SUBMITTED", event_time=3)
    store.apply_event("a-order", event_id="as", status="SUBMITTED", event_time=3)
    store.apply_event("a-order", event_id="ar", status="REJECTED", rejection_reason="risk rejected", event_time=4)

    assert [item.order_id for item in store.list_orders()] == ["a-order", "z-order"]
    assert [item.order_id for item in store.list_orders(active_only=True)] == ["z-order"]
    assert store.list_orders(active_only=True, limit=1)[0].order_id == "z-order"
    with pytest.raises(ValueError, match="limit"):
        store.list_orders(limit=0)



def test_account_snapshot_load_rejects_non_finite_json(tmp_path):
    import sqlite3

    database = tmp_path / "corrupt-snapshot.sqlite3"
    store = PaperOrderStateStore(database)
    store.save_account_snapshot(
        "corrupt-load", {"balance": 200.0, "position": None}, expected_version=0,
    )
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE paper_account_snapshots SET payload_json=? WHERE account_key=?",
            ('{"balance":NaN,"position":null}', "corrupt-load"),
        )
    with pytest.raises(ValueError, match="模拟账户快照损坏"):
        store.load_account_snapshot("corrupt-load")


def test_account_snapshot_load_rejects_duplicate_json_keys(tmp_path):
    import sqlite3

    database = tmp_path / "duplicate-snapshot.sqlite3"
    store = PaperOrderStateStore(database)
    store.save_account_snapshot(
        "duplicate", {"balance": 200.0}, expected_version=0,
    )
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE paper_account_snapshots SET payload_json=? WHERE account_key=?",
            ('{"balance":200,"balance":1}', "duplicate"),
        )
    with pytest.raises(ValueError, match="模拟账户快照损坏"):
        store.load_account_snapshot("duplicate")


def test_account_snapshot_load_rejects_oversized_integer_json(tmp_path):
    import sqlite3

    database = tmp_path / "oversized-snapshot.sqlite3"
    store = PaperOrderStateStore(database)
    store.save_account_snapshot(
        "oversized", {"balance": 200.0}, expected_version=0,
    )
    payload = '{"balance":' + ("9" * 400) + '}'
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE paper_account_snapshots SET payload_json=? WHERE account_key=?",
            (payload, "oversized"),
        )
    with pytest.raises(ValueError, match="模拟账户快照损坏"):
        store.load_account_snapshot("oversized")


def test_account_snapshot_uses_versioned_sqlite_storage(tmp_path):
    store = make_store(tmp_path)
    assert store.load_account_snapshot("paper-main") is None
    version = store.save_account_snapshot(
        "paper-main", {"balance": 200.0, "position": None}, expected_version=0
    )
    assert version == 1
    restored = store.load_account_snapshot("paper-main")
    assert restored["version"] == 1
    assert restored["state"]["balance"] == 200.0
    with pytest.raises(RuntimeError, match="版本冲突"):
        store.save_account_snapshot(
            "paper-main", {"balance": 999.0}, expected_version=0
        )
    assert store.load_account_snapshot("paper-main")["state"]["balance"] == 200.0


def test_account_and_order_fill_commit_atomically_and_is_idempotent(tmp_path):
    store = make_store(tmp_path)
    store.save_account_snapshot(
        "paper-main", {"balance": 200.0, "position": None}, expected_version=0
    )
    register_account_open_order(store, "atomic-1", "BTCUSDT", 0.5, "paper-main", created_at=10)
    store.apply_event(
        "atomic-1", event_id="atomic-1:submitted", status="SUBMITTED",
        expected_version=0, event_time=11,
    )
    result = store.commit_account_fill(
        "paper-main",
        {"balance": 199.95, "position": {"symbol": "BTCUSDT", "quantity": 0.5}},
        expected_account_version=1,
        order_id="atomic-1",
        expected_order_version=1,
        filled_quantity=0.5,
        average_fill_price=100.0,
        fill_fee=0.05,
        event_id="atomic-1:atomic-fill",
        event_time=12,
    )
    assert result["account_version"] == 2
    assert result["account_state"] == {
        "balance": 199.95,
        "position": {"symbol": "BTCUSDT", "quantity": 0.5},
        "funding_reconciliation_required": True,
    }
    assert store.get_funding_ledger_state("paper-main")["status"] == "reconciliation_required"
    assert result["order"].status == "FILLED"
    assert result["idempotent_replay"] is False
    with store._connect() as db:
        evidence = db.execute(
            "SELECT fill_quantity, fill_price, fee, fill_timestamp FROM paper_fill_evidence WHERE event_id=?",
            ("atomic-1:atomic-fill",),
        ).fetchone()
        assert tuple(evidence) == pytest.approx((0.5, 100.0, 0.05, 12.0))
    replay = store.commit_account_fill(
        "paper-main",
        {"balance": 199.95, "position": {"symbol": "BTCUSDT", "quantity": 0.5}},
        expected_account_version=1,
        order_id="atomic-1",
        expected_order_version=1,
        filled_quantity=0.5,
        average_fill_price=100.0,
        fill_fee=0.05,
        event_id="atomic-1:atomic-fill",
        event_time=12,
    )
    assert replay["idempotent_replay"] is True
    assert replay["account_version"] == 2
    assert replay["account_state"] == {
        "balance": 199.95,
        "position": {"symbol": "BTCUSDT", "quantity": 0.5},
        "funding_reconciliation_required": True,
    }
    assert store.load_account_snapshot("paper-main")["state"]["balance"] == 199.95
    with pytest.raises(ValueError, match="event_id"):
        store.commit_account_fill(
            "paper-main",
            {"balance": 199.95, "position": {"symbol": "BTCUSDT", "quantity": 0.5}},
            expected_account_version=1, order_id="atomic-1",
            expected_order_version=1, filled_quantity=0.5,
            average_fill_price=100.0, fill_fee=0.06,
            event_id="atomic-1:atomic-fill", event_time=12,
        )
    assert [event["to_status"] for event in store.list_events("atomic-1")] == [
        "SUBMITTED", "FILLED"
    ]


def test_atomic_account_order_commit_rolls_back_both_on_version_conflict(tmp_path):
    store = make_store(tmp_path)
    store.save_account_snapshot(
        "paper-main", {"balance": 200.0}, expected_version=0
    )
    register_account_open_order(store, "atomic-2", "ETHUSDT", 1, "paper-main", created_at=10)
    store.apply_event(
        "atomic-2", event_id="atomic-2:submitted", status="SUBMITTED",
        expected_version=0, event_time=11,
    )
    with pytest.raises(RuntimeError, match="账户版本冲突"):
        store.commit_account_fill(
            "paper-main", {"balance": 190.0},
            expected_account_version=0,
            order_id="atomic-2", expected_order_version=1,
            filled_quantity=1, average_fill_price=10,
            event_id="atomic-2:fill", event_time=12,
        )
    assert store.load_account_snapshot("paper-main")["state"]["balance"] == 200.0
    assert store.get_order("atomic-2").status == "SUBMITTED"
    assert len(store.list_events("atomic-2")) == 1


def test_atomic_commit_rejects_partial_quantity_and_conflicting_event_reuse(tmp_path):
    store = make_store(tmp_path)
    store.save_account_snapshot("paper-main", {"balance": 200.0}, expected_version=0)
    register_account_open_order(store, "atomic-3", "BTCUSDT", 2, "paper-main", created_at=10)
    store.apply_event("atomic-3", event_id="atomic-3:s", status="SUBMITTED", event_time=11)
    with pytest.raises(ValueError, match="完整订单数量"):
        store.commit_account_fill(
            "paper-main", {"balance": 199.0}, expected_account_version=1,
            order_id="atomic-3", expected_order_version=1,
            filled_quantity=1, average_fill_price=100,
            event_id="atomic-3:partial", event_time=12,
        )
    assert store.get_order("atomic-3").status == "SUBMITTED"
    assert store.load_account_snapshot("paper-main")["version"] == 1
    with pytest.raises(ValueError, match="event_id"):
        store.commit_account_fill(
            "paper-main", {"balance": 199.0}, expected_account_version=1,
            order_id="atomic-3", expected_order_version=1,
            filled_quantity=2, average_fill_price=100,
            event_id="atomic-3:s", event_time=12,
        )



def test_incremental_fills_use_weighted_average_and_event_idempotency(tmp_path):
    store = make_store(tmp_path)
    store.register_order("inc-1", "BTCUSDT", "BUY", 2, created_at=1)
    store.apply_event("inc-1", event_id="inc-1:submit", status="SUBMITTED", event_time=2)

    first = store.apply_fill(
        "inc-1", event_id="inc-1:fill-a", fill_quantity=0.5,
        fill_price=100, expected_version=1, event_time=3,
    )
    assert first.status == "PARTIALLY_FILLED"
    assert first.filled_quantity == pytest.approx(0.5)
    assert first.average_fill_price == pytest.approx(100)

    second = store.apply_fill(
        "inc-1", event_id="inc-1:fill-b", fill_quantity=0.5,
        fill_price=110, expected_version=2, event_time=4,
    )
    assert second.status == "PARTIALLY_FILLED"
    assert second.filled_quantity == pytest.approx(1)
    assert second.remaining_quantity == pytest.approx(1)
    assert second.average_fill_price == pytest.approx(105)

    replay = store.apply_fill(
        "inc-1", event_id="inc-1:fill-b", fill_quantity=0.5,
        fill_price=110, expected_version=2, event_time=4,
    )
    assert replay == second
    with pytest.raises(ValueError, match="不同成交内容"):
        store.apply_fill(
            "inc-1", event_id="inc-1:fill-b", fill_quantity=0.25,
            fill_price=110, expected_version=2, event_time=4,
        )
    assert len(store.list_events("inc-1")) == 3


def test_late_fill_during_cancel_pending_preserves_cancel_state_and_final_partial(tmp_path):
    store = make_store(tmp_path)
    store.register_order("inc-2", "ETHUSDT", "SELL", 2, created_at=1)
    store.apply_event("inc-2", event_id="inc-2:submit", status="SUBMITTED", event_time=2)
    partial = store.apply_fill(
        "inc-2", event_id="inc-2:fill-a", fill_quantity=0.5,
        fill_price=200, expected_version=1, event_time=3,
    )
    pending = store.apply_event(
        "inc-2", event_id="inc-2:cancel-pending", status="CANCEL_PENDING",
        expected_version=2, event_time=4,
    )
    late = store.apply_fill(
        "inc-2", event_id="inc-2:late-fill", fill_quantity=0.25,
        fill_price=212, expected_version=3, event_time=5,
    )
    assert late.status == "CANCEL_PENDING"
    assert late.filled_quantity == pytest.approx(0.75)
    assert late.remaining_quantity == pytest.approx(1.25)
    assert late.average_fill_price == pytest.approx((0.5 * 200 + 0.25 * 212) / 0.75)

    cancelled = store.apply_event(
        "inc-2", event_id="inc-2:cancelled", status="CANCELLED",
        expected_version=4, event_time=6,
    )
    assert cancelled.status == "CANCELLED"
    assert cancelled.filled_quantity == pytest.approx(0.75)
    assert cancelled.remaining_quantity == pytest.approx(1.25)
    assert cancelled.is_terminal
    assert store.get_recovery_status("inc-2")["automatic_resubmit_allowed"] is False


def test_incremental_fill_rejects_overfill_stale_version_and_terminal_order(tmp_path):
    store = make_store(tmp_path)
    store.register_order("inc-3", "SOLUSDT", "BUY", 1, created_at=1)
    store.apply_event("inc-3", event_id="inc-3:submit", status="SUBMITTED", event_time=2)
    with pytest.raises(ValueError, match="不能超过"):
        store.apply_fill(
            "inc-3", event_id="inc-3:overfill", fill_quantity=1.1,
            fill_price=10, expected_version=1, event_time=3,
        )
    with pytest.raises(RuntimeError, match="版本冲突"):
        store.apply_fill(
            "inc-3", event_id="inc-3:stale", fill_quantity=0.25,
            fill_price=10, expected_version=0, event_time=3,
        )
    filled = store.apply_fill(
        "inc-3", event_id="inc-3:fill", fill_quantity=1,
        fill_price=10, expected_version=1, event_time=3,
    )
    assert filled.status == "FILLED"
    with pytest.raises(ValueError, match="不允许新增成交"):
        store.apply_fill(
            "inc-3", event_id="inc-3:late", fill_quantity=0.1,
            fill_price=10, expected_version=2, event_time=4,
        )



def test_atomic_account_partial_fill_commits_snapshot_and_order_together(tmp_path):
    store = make_store(tmp_path)
    store.save_account_snapshot("partial-account", {"balance": 200, "position_qty": 0}, expected_version=0)
    register_account_open_order(store, "partial-atomic", "BTCUSDT", 1, "partial-account", created_at=1)
    store.apply_event("partial-atomic", event_id="partial-submit", status="SUBMITTED", event_time=2)

    result = store.commit_account_partial_fill(
        "partial-account",
        {"balance": 199.95, "position_qty": 0.5},
        expected_account_version=1,
        order_id="partial-atomic",
        expected_order_version=1,
        fill_quantity=0.5,
        fill_price=100,
        event_id="partial-fill-a",
        event_time=3,
    )

    assert result["idempotent_replay"] is False
    assert result["account_version"] == 2
    assert result["account_state"] == {
        "balance": 199.95, "position_qty": 0.5
    }
    assert result["order"].status == "PARTIALLY_FILLED"
    assert result["order"].filled_quantity == pytest.approx(0.5)
    assert result["order"].remaining_quantity == pytest.approx(0.5)
    assert store.load_account_snapshot("partial-account")["state"] == {
        "balance": 199.95, "position_qty": 0.5
    }
    assert store.list_events("partial-atomic")[-1]["event_id"] == "partial-fill-a"


def test_atomic_account_partial_fill_is_idempotent_and_rejects_conflicting_reuse(tmp_path):
    store = make_store(tmp_path)
    store.save_account_snapshot("partial-replay", {"balance": 200}, expected_version=0)
    register_account_open_order(store, "partial-replay-order", "ETHUSDT", 1, "partial-replay", created_at=1)
    store.apply_event("partial-replay-order", event_id="partial-replay-submit", status="SUBMITTED", event_time=2)
    kwargs = dict(
        account_key="partial-replay",
        account_state={"balance": 199.9},
        expected_account_version=1,
        order_id="partial-replay-order",
        expected_order_version=1,
        fill_quantity=0.5,
        fill_price=200,
        event_id="partial-replay-fill",
        event_time=3,
    )
    first = store.commit_account_partial_fill(**kwargs)
    replay = store.commit_account_partial_fill(
        **{
            **kwargs,
            # 模拟数据库提交成功、进程未更新内存后重启：
            # 调用方可能基于已恢复状态构造不同的候选快照，重放必须只返回原结果。
            "account_state": {"balance": 198.9, "recovered": True},
            "expected_account_version": 2,
            "expected_order_version": 2,
            "event_time": 4,
        }
    )
    assert replay["idempotent_replay"] is True
    assert replay["order"] == first["order"]
    assert replay["account_version"] == 2
    assert replay["account_state"] == {"balance": 199.9}
    assert store.load_account_snapshot("partial-replay")["version"] == 2
    assert store.load_account_snapshot("partial-replay")["state"] == {"balance": 199.9}
    assert len(store.list_events("partial-replay-order")) == 2
    with pytest.raises(ValueError, match="不同账户增量成交内容"):
        store.commit_account_partial_fill(
            **{**kwargs, "fill_quantity": 0.4}
        )


def test_paper_fill_evidence_is_atomic_immutable_and_idempotent(tmp_path):
    store = make_store(tmp_path)
    store.save_account_snapshot("evidence-account", {"balance": 200}, expected_version=0)
    intent = {
        "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
        "quantity": 1, "stop_loss": 90, "take_profit": None,
        "is_altcoin": False, "short_approved": False,
        "decision_timestamp": 2.5, "decision_timestamp_unit": "s",
        "arrival_mid_price": 100.0,
        "market_regime": "high_volatility", "market_regime_version": "v1",
        "orderbook_snapshot_timestamp": 2500,
        "orderbook_snapshot_timestamp_unit": "ms",
        "orderbook_snapshot_age_ms": 0, "spread_bps": 2.0,
        "bid_depth_usdt": 10000.0, "ask_depth_usdt": 12000.0,
        "decision_context_version": 1,
    }
    store.register_order_with_intent(
        "evidence-order", "BTCUSDT", "BUY", 1,
        account_key="evidence-account", intent=intent, created_at=2,
    )
    store.apply_event(
        "evidence-order", event_id="evidence-submit", status="SUBMITTED",
        event_time=3,
    )
    kwargs = {
        "account_key": "evidence-account",
        "account_state": {"balance": 199.9},
        "expected_account_version": 1,
        "order_id": "evidence-order",
        "expected_order_version": 1,
        "fill_quantity": 0.5,
        "fill_price": 100.1,
        "fill_fee": 0.05005,
        "event_id": "evidence-fill-1",
        "event_time": 4,
    }
    first = store.commit_account_partial_fill(**kwargs)
    assert first["idempotent_replay"] is False
    with store._connect() as db:
        row = db.execute(
            "SELECT * FROM paper_fill_evidence WHERE event_id=?",
            ("evidence-fill-1",),
        ).fetchone()
        assert row["fill_quantity"] == pytest.approx(0.5)
        assert row["fill_price"] == pytest.approx(100.1)
        assert row["fee"] == pytest.approx(0.05005)
        context = json.loads(row["decision_context_json"])
        assert context["arrival_mid_price"] == pytest.approx(100.0)
        assert context["market_regime"] == "high_volatility"
        assert context["spread_bps"] == pytest.approx(2.0)
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute(
                "UPDATE paper_fill_evidence SET fill_price=101 WHERE event_id=?",
                ("evidence-fill-1",),
            )
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute(
                "DELETE FROM paper_fill_evidence WHERE event_id=?",
                ("evidence-fill-1",),
            )
    replay = store.commit_account_partial_fill(**kwargs)
    assert replay["idempotent_replay"] is True
    with store._connect() as db:
        assert db.execute(
            "SELECT COUNT(*) FROM paper_fill_evidence WHERE event_id=?",
            ("evidence-fill-1",),
        ).fetchone()[0] == 1
    with pytest.raises(ValueError, match="不同账户增量成交内容"):
        store.commit_account_partial_fill(**{**kwargs, "fill_fee": 0.06})




def test_fill_evidence_query_is_account_symbol_scoped_and_stably_paginated(tmp_path):
    store = make_store(tmp_path)

    def add_account_fills(account, prefix, symbol, base_time):
        snapshot = store.load_account_snapshot(account)
        if snapshot is None:
            store.save_account_snapshot(account, {"balance": 200}, expected_version=0)
            account_version = 1
        else:
            account_version = snapshot["version"]
        order = store.register_order_with_intent(
            f"{prefix}-order", symbol, "BUY", 3,
            account_key=account,
            intent={
                "intent_type": "OPEN", "symbol": symbol, "side": "long",
                "quantity": 3, "stop_loss": 90, "take_profit": None,
                "is_altcoin": False, "short_approved": False,
            },
            created_at=base_time,
        )
        submitted = store.apply_event(
            order.order_id, event_id=f"{prefix}-submit",
            status="SUBMITTED", event_time=base_time + 0.1,
        )
        order_version = submitted.version
        for index, timestamp in enumerate((base_time + 1, base_time + 1, base_time + 2)):
            result = store.commit_account_partial_fill(
                account, {"balance": 199 - index},
                expected_account_version=account_version,
                order_id=order.order_id, expected_order_version=order_version,
                fill_quantity=1, fill_price=100 + index,
                event_id=f"{prefix}-fill-{index}", event_time=timestamp,
            )
            account_version = result["account_version"]
            order_version = result["order"].version

    add_account_fills("funding-account-a", "a", "BTCUSDT", 10)
    add_account_fills("funding-account-b", "b", "BTCUSDT", 20)
    add_account_fills("funding-account-a", "a-eth", "ETHUSDT", 30)

    first = store.list_fill_evidence_for_account(
        "funding-account-a", "BTCUSDT", limit=2,
    )
    assert first["has_more"] is True
    assert [item["event_id"] for item in first["items"]] == [
        "a-fill-0", "a-fill-1",
    ]
    assert first["next_cursor"] == {
        "fill_timestamp": 11.0, "event_id": "a-fill-1",
    }

    second = store.list_fill_evidence_for_account(
        "funding-account-a", "BTCUSDT", after=first["next_cursor"], limit=2,
    )
    assert second["has_more"] is False
    assert [item["event_id"] for item in second["items"]] == ["a-fill-2"]
    assert all(item["account_key"] == "funding-account-a" for item in first["items"] + second["items"])
    assert all(item["symbol"] == "BTCUSDT" for item in first["items"] + second["items"])
    assert all(
        item["fill_time_basis"] == "paper_engine_event_time_seconds"
        for item in first["items"] + second["items"]
    )
    assert store.list_fill_evidence_for_account(
        "funding-account-a", "BTCUSDT", start_timestamp=11, end_timestamp=11,
    )["items"][0]["event_id"] == "a-fill-0"
    assert store.list_fill_evidence_for_account(
        "funding-account-a", "ETHUSDT",
    )["items"][0]["event_id"] == "a-eth-fill-0"
    assert store.list_fill_evidence_for_account(
        "funding-account-b", "BTCUSDT",
    )["items"][0]["event_id"] == "b-fill-0"


def test_legacy_fill_evidence_migrates_as_unclassified_time_basis(tmp_path):
    path = tmp_path / "legacy-fill-evidence.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute(
            """CREATE TABLE paper_fill_evidence (
                event_id TEXT PRIMARY KEY,
                order_id TEXT NOT NULL,
                account_key TEXT NOT NULL,
                fill_quantity REAL NOT NULL,
                fill_price REAL NOT NULL,
                fee REAL,
                fill_timestamp REAL NOT NULL,
                decision_context_json TEXT NOT NULL,
                evidence_schema_version INTEGER NOT NULL DEFAULT 1,
                created_at REAL NOT NULL
            )"""
        )
        db.execute(
            """INSERT INTO paper_fill_evidence (
                event_id, order_id, account_key, fill_quantity, fill_price,
                fee, fill_timestamp, decision_context_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            ("legacy-event", "legacy-order", "legacy-account", 1, 100, 0, 10,
             "{}", 11),
        )

    PaperOrderStateStore(path)
    with sqlite3.connect(path) as db:
        row = db.execute(
            "SELECT fill_time_basis FROM paper_fill_evidence WHERE event_id=?",
            ("legacy-event",),
        ).fetchone()
    assert row == ("legacy_unclassified",)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"symbol": "btcusdt"},
        {"symbol": "BTCUSDT", "limit": 0},
        {"symbol": "BTCUSDT", "limit": True},
        {"symbol": "BTCUSDT", "start_timestamp": 5, "end_timestamp": 4},
        {"symbol": "BTCUSDT", "after": {"fill_timestamp": 1}},
    ],
)
def test_fill_evidence_query_rejects_invalid_pagination_arguments(tmp_path, kwargs):
    store = make_store(tmp_path)
    symbol = kwargs.pop("symbol")
    with pytest.raises(ValueError):
        store.list_fill_evidence_for_account("paper-main", symbol, **kwargs)



def test_atomic_account_partial_fill_rolls_back_snapshot_on_order_cas_conflict(tmp_path):
    store = make_store(tmp_path)
    store.save_account_snapshot("partial-rollback", {"balance": 200}, expected_version=0)
    register_account_open_order(store, "partial-rollback-order", "SOLUSDT", 1, "partial-rollback", created_at=1)
    store.apply_event("partial-rollback-order", event_id="partial-rollback-submit", status="SUBMITTED", event_time=2)
    with pytest.raises(RuntimeError, match="订单版本冲突"):
        store.commit_account_partial_fill(
            "partial-rollback",
            {"balance": 199},
            expected_account_version=1,
            order_id="partial-rollback-order",
            expected_order_version=0,
            fill_quantity=0.5,
            fill_price=10,
            event_id="partial-rollback-fill",
            event_time=3,
        )
    snapshot = store.load_account_snapshot("partial-rollback")
    order = store.get_order("partial-rollback-order")
    assert snapshot["version"] == 1
    assert snapshot["state"] == {"balance": 200}
    assert order.status == "SUBMITTED"
    assert order.filled_quantity == 0
    assert len(store.list_events("partial-rollback-order")) == 1


def test_order_and_open_intent_are_registered_atomically_and_recovered(tmp_path):
    path = tmp_path / "intent.sqlite3"
    store = PaperOrderStateStore(path)
    intent = {
        "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
        "quantity": 0.25, "stop_loss": 90000.0, "take_profit": 110000.0,
        "is_altcoin": False, "short_approved": False,
    }
    order = store.register_order_with_intent(
        "intent-open-1", "BTCUSDT", "BUY", 0.25,
        account_key="paper-main", intent=intent, created_at=10,
    )
    assert order.status == "NEW"
    restored = PaperOrderStateStore(path)
    record = restored.get_order_intent("paper-main", "intent-open-1")
    assert record["payload"] == intent
    assert restored.list_order_intents("paper-main", intent_type="OPEN") == [record]


def test_v2_open_intent_storage_round_trip_and_backup_restore(tmp_path):
    path = tmp_path / "intent-v2.sqlite3"
    backup = tmp_path / "intent-v2-backup.sqlite3"
    restored_path = tmp_path / "intent-v2-restored.sqlite3"
    store = PaperOrderStateStore(path)
    intent = {
        "intent_type": "OPEN", "intent_schema_version": 2,
        "symbol": "BTCUSDT", "side": "long", "quantity": 0.1,
        "stop_loss": 90000, "take_profit": None,
        "is_altcoin": False, "short_approved": False,
        "target_notional_quote": "9000",
        "notional_quote_asset": "USDT",
        "notional_reference_price": "90000",
        "notional_reference_price_kind": "arrival_mid",
        "notional_reference_timestamp_ms": 1700000000000,
        "notional_calculation_version": 1,
        "decision_timestamp": 1700000000,
        "decision_timestamp_unit": "s",
        "arrival_mid_price": 90000,
        "market_regime": "trend_normal",
        "market_regime_version": "market_regime_v1",
        "orderbook_snapshot_timestamp": 1700000000000,
        "orderbook_snapshot_timestamp_unit": "ms",
        "orderbook_snapshot_age_ms": 0,
        "spread_bps": 2,
        "bid_depth_usdt": 10000,
        "ask_depth_usdt": 10000,
        "decision_context_version": 1,
    }
    store.register_order_with_intent(
        "intent-v2-roundtrip", "BTCUSDT", "BUY", 0.1,
        account_key="paper-v2", intent=intent, created_at=10,
    )
    record = store.get_order_intent("paper-v2", "intent-v2-roundtrip")
    assert record["schema_version"] == 2
    assert record["payload"] == intent
    assert store.list_order_intents("paper-v2", intent_type="OPEN") == [record]

    store.backup_to(backup)
    verified = PaperOrderStateStore.verify_backup(backup)
    assert verified["valid"] is True
    restored = PaperOrderStateStore.restore_to_new_path(backup, restored_path)
    restored_record = restored.get_order_intent("paper-v2", "intent-v2-roundtrip")
    assert restored_record["schema_version"] == 2
    assert restored_record["payload"] == intent


def test_atomic_open_registration_persists_v2_schema_version(tmp_path):
    store = make_store(tmp_path)
    intent = {
        "intent_type": "OPEN", "intent_schema_version": 2,
        "symbol": "BTCUSDT", "side": "long", "quantity": 0.1,
        "stop_loss": 90000, "take_profit": None,
        "is_altcoin": False, "short_approved": False,
        "target_notional_quote": "9000",
        "notional_quote_asset": "USDT",
        "notional_reference_price": "90000",
        "notional_reference_price_kind": "arrival_mid",
        "notional_reference_timestamp_ms": 1700000000000,
        "notional_calculation_version": 1,
        "decision_timestamp": 1700000000,
        "decision_timestamp_unit": "s",
        "arrival_mid_price": 90000,
        "market_regime": "trend_normal",
        "market_regime_version": "market_regime_v1",
        "orderbook_snapshot_timestamp": 1700000000000,
        "orderbook_snapshot_timestamp_unit": "ms",
        "orderbook_snapshot_age_ms": 0,
        "spread_bps": 2,
        "bid_depth_usdt": 10000,
        "ask_depth_usdt": 10000,
        "decision_context_version": 1,
    }
    store.register_open_order_with_intent(
        "intent-v2-atomic", "BTCUSDT", "BUY", 0.1,
        account_key="paper-v2-atomic", intent=intent,
        expected_account_version=0, created_at=10,
    )
    record = store.get_order_intent("paper-v2-atomic", "intent-v2-atomic")
    assert record["schema_version"] == 2
    assert record["payload"] == intent


@pytest.mark.parametrize("schema_version", [0, 3, True, "2", 2.0])
def test_order_intent_storage_rejects_unsupported_schema_version(tmp_path, schema_version):
    store = make_store(tmp_path)
    intent = {
        "intent_type": "OPEN", "intent_schema_version": schema_version,
        "symbol": "BTCUSDT", "side": "long", "quantity": 0.1,
        "stop_loss": 90000, "take_profit": None,
        "is_altcoin": False, "short_approved": False,
    }
    with pytest.raises(ValueError, match="schema版本"):
        store.register_order_with_intent(
            "invalid-schema-order", "BTCUSDT", "BUY", 0.1,
            account_key="paper-schema", intent=intent,
        )


def test_order_intent_rejects_account_mismatch_and_invalid_risk_fields(tmp_path):
    store = make_store(tmp_path)
    intent = {
        "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
        "quantity": 1, "stop_loss": None, "take_profit": None,
        "is_altcoin": False, "short_approved": False,
    }
    with pytest.raises(ValueError, match="stop_loss"):
        store.register_order_with_intent(
            "bad-intent", "BTCUSDT", "BUY", 1,
            account_key="paper-main", intent=intent,
        )
    valid = {**intent, "stop_loss": 90000}
    store.register_order_with_intent(
        "good-intent", "BTCUSDT", "BUY", 1,
        account_key="paper-main", intent=valid,
    )
    assert store.get_order_intent("other-account", "good-intent") is None
    with pytest.raises(ValueError, match="专项审核"):
        store.register_order_with_intent(
            "unapproved-short", "BTCUSDT", "SELL", 1,
            account_key="paper-main",
            intent={**valid, "side": "short"},
        )


def _tradfi_open_intent(**overrides):
    value = {
        "intent_type": "OPEN", "asset_class": "us_equity_perp",
        "symbol": "NVDAUSDT", "side": "long", "quantity": 1,
        "stop_loss": 95, "take_profit": 110, "is_altcoin": False,
        "short_approved": False, "contract_type": "TRADIFI_PERPETUAL",
        "underlying_type": "EQUITY", "underlying_subtype": ["STOCK"],
        "classification_evidence": "binance_live_exchange_info_verified",
        "contract_status": "TRADING", "margin_asset": "USDT",
        "settlement_asset": "USDT", "leverage": 2,
        "project_max_leverage": 3, "exchange_max_leverage": 10,
        "market_gate": {"status": "success", "allowed": True,
                        "paper_only": True, "automatic_trading_allowed": False},
        "risk_gate": {"status": "success", "allowed": True,
                      "paper_only": True, "automatic_trading_allowed": False},
        "market_snapshot_sha256": "a" * 64,
        "risk_snapshot_sha256": "b" * 64,
    }
    value.update(overrides)
    return value


def test_stock_perpetual_open_intent_requires_verified_binance_contract_and_risk_evidence(tmp_path):
    store = make_store(tmp_path)
    intent = _tradfi_open_intent()
    order = store.register_order_with_intent(
        "stock-perp-open", "NVDAUSDT", "BUY", 1,
        account_key="paper-main", intent=intent,
    )
    assert store.get_order_intent("paper-main", order.order_id)["payload"] == intent


def test_stock_perpetual_above_three_x_requires_named_admin_approval(tmp_path):
    store = make_store(tmp_path)
    intent = _tradfi_open_intent(
        leverage=4, project_max_leverage=5, exchange_max_leverage=10,
        operator_leverage_approval={
            "source": "named_admin_operator",
            "operator_id": "risk-admin-01",
            "approval_id": "approval-2026-001",
            "approved_at_ms": 1800000000000,
            "approved_max_leverage": 5,
        },
    )
    order = store.register_order_with_intent(
        "stock-perp-manual-leverage", "NVDAUSDT", "BUY", 1,
        account_key="paper-main", intent=intent,
    )
    assert store.get_order_intent("paper-main", order.order_id)["payload"] == intent


def test_stock_perpetual_above_three_x_rejects_missing_admin_approval(tmp_path):
    store = make_store(tmp_path)
    intent = _tradfi_open_intent(leverage=4, project_max_leverage=5)
    with pytest.raises(ValueError, match="具名管理员审批"):
        store.register_order_with_intent(
            "stock-perp-no-admin-approval", "NVDAUSDT", "BUY", 1,
            account_key="paper-main", intent=intent,
        )


@pytest.mark.parametrize("overrides,match", [
    ({"classification_evidence": "candidate_only_live_value_unverified"}, "实时exchangeInfo验证"),
    ({"underlying_subtype": ["ETF"]}, "不在允许范围"),
    ({"settlement_asset": "USDC"}, "USDT保证金及USDT结算"),
    ({"contract_status": "PENDING_TRADING"}, "当前不可交易"),
    ({"leverage": 4, "project_max_leverage": 3}, "人工策略上限"),
    ({"leverage": 11, "exchange_max_leverage": 10}, "Binance合约档位"),
    ({"market_gate": {"status": "success", "allowed": False,
                      "paper_only": True, "automatic_trading_allowed": False}}, "market_gate"),
    ({"risk_snapshot_sha256": "invalid"}, "risk_snapshot_sha256"),
])
def test_stock_perpetual_open_intent_fails_closed_on_unverified_or_unsafe_inputs(
    tmp_path, overrides, match
):
    store = make_store(tmp_path)
    intent = _tradfi_open_intent(**overrides)
    with pytest.raises(ValueError, match=match):
        store.register_order_with_intent(
            "stock-perp-rejected", "NVDAUSDT", "BUY", 1,
            account_key="paper-main", intent=intent,
        )


def test_close_intent_requires_position_identity_and_reason(tmp_path):
    store = make_store(tmp_path)
    intent = {
        "intent_type": "CLOSE", "symbol": "ETHUSDT", "side": "long",
        "quantity": 0.5, "reason": "manual",
        "position_identity": "position-uuid-1",
    }
    order = store.register_order_with_intent(
        "intent-close-1", "ETHUSDT", "SELL", 0.5,
        account_key="paper-main", intent=intent,
    )
    assert store.get_order_intent("paper-main", order.order_id)["payload"]["position_identity"] == "position-uuid-1"
    with pytest.raises(ValueError, match="position_identity"):
        store.register_order_with_intent(
            "intent-close-2", "ETHUSDT", "SELL", 0.5,
            account_key="paper-main", intent={**intent, "position_identity": ""},
        )


def test_commit_account_cancel_atomically_updates_snapshot_order_and_event(tmp_path):
    store = make_store(tmp_path)
    store.save_account_snapshot(
        "paper-main", {"balance": 200, "position": None}, expected_version=0,
    )
    order = register_account_open_order(store, "atomic-cancel", "BTCUSDT", 2, "paper-main", created_at=1)
    submitted = store.apply_event(
        order.order_id, event_id="atomic-cancel-submit",
        status="SUBMITTED", expected_version=0, event_time=2,
    )
    pending = store.apply_event(
        order.order_id, event_id="atomic-cancel-pending",
        status="CANCEL_PENDING", expected_version=submitted.version, event_time=3,
    )
    result = store.commit_account_cancel(
        "paper-main", {"balance": 200, "position": None},
        expected_account_version=1, order_id=order.order_id,
        expected_order_version=pending.version,
        event_id="atomic-cancel-confirm", event_time=4,
    )
    assert result["order"].status == "CANCELLED"
    assert result["order"].filled_quantity == 0
    assert store.load_account_snapshot("paper-main")["version"] == 2
    replay = store.commit_account_cancel(
        "paper-main", {"balance": 200, "position": None},
        expected_account_version=1, order_id=order.order_id,
        expected_order_version=pending.version,
        event_id="atomic-cancel-confirm", event_time=4,
    )
    assert replay["idempotent_replay"] is True
    assert replay["account_version"] == 2
    assert len(store.list_events(order.order_id)) == 3


def test_commit_account_cancel_rolls_back_on_stale_account_version(tmp_path):
    store = make_store(tmp_path)
    store.save_account_snapshot("paper-main", {"balance": 200}, expected_version=0)
    order = register_account_open_order(store, "atomic-cancel-cas", "BTCUSDT", 1, "paper-main", created_at=1)
    submitted = store.apply_event(
        order.order_id, event_id="atomic-cancel-cas-submit",
        status="SUBMITTED", expected_version=0, event_time=2,
    )
    pending = store.apply_event(
        order.order_id, event_id="atomic-cancel-cas-pending",
        status="CANCEL_PENDING", expected_version=submitted.version, event_time=3,
    )
    with pytest.raises(RuntimeError, match="账户版本冲突"):
        store.commit_account_cancel(
            "paper-main", {"balance": 199},
            expected_account_version=0, order_id=order.order_id,
            expected_order_version=pending.version,
            event_id="atomic-cancel-cas-confirm", event_time=4,
        )
    assert store.get_order(order.order_id).status == "CANCEL_PENDING"
    assert store.load_account_snapshot("paper-main")["state"]["balance"] == 200


def test_account_lease_rejects_clock_rollback_and_old_owner_write(tmp_path, monkeypatch):
    store = make_store(tmp_path)
    assert store.acquire_account_lease(
        "clock-account", "worker-a", ttl_seconds=30, now=1000,
    )
    assert store.acquire_account_lease(
        "clock-account", "worker-b", ttl_seconds=30, now=900,
    ) is False
    assert store.renew_account_lease(
        "clock-account", "worker-a", ttl_seconds=30, now=900,
    ) is False
    import backend.trading.paper_order_state as state_module
    monkeypatch.setattr(state_module.time, "time", lambda: 900)
    with pytest.raises(RuntimeError, match="时钟回拨"):
        store.save_account_snapshot(
            "clock-account", {"balance": 200}, expected_version=0,
            lease_owner_id="worker-a",
        )
    lease = store.get_account_lease("clock-account")
    assert lease["owner_id"] == "worker-a"
    assert lease["lease_until"] == 1030


def test_account_lease_excludes_other_workers_and_allows_expired_takeover(tmp_path):
    store = make_store(tmp_path)
    assert store.acquire_account_lease("paper-main", "worker-a", ttl_seconds=5, now=10)
    assert store.acquire_account_lease("paper-main", "worker-b", ttl_seconds=5, now=12) is False
    assert store.renew_account_lease("paper-main", "worker-a", ttl_seconds=5, now=14)
    assert store.get_account_lease("paper-main")["owner_id"] == "worker-a"
    assert store.acquire_account_lease("paper-main", "worker-b", ttl_seconds=5, now=20)
    assert store.renew_account_lease("paper-main", "worker-a", ttl_seconds=5, now=21) is False
    assert store.release_account_lease("paper-main", "worker-a") is False
    assert store.release_account_lease("paper-main", "worker-b") is True
    assert store.get_account_lease("paper-main") is None


def test_account_lease_release_is_owner_scoped(tmp_path):
    store = make_store(tmp_path)
    assert store.acquire_account_lease("paper-main", "owner-a", now=100)
    assert store.release_account_lease("paper-main", "owner-b") is False
    assert store.get_account_lease("paper-main")["owner_id"] == "owner-a"


def test_account_lease_fences_order_and_account_writes_inside_transactions(tmp_path):
    store = make_store(tmp_path)
    assert store.acquire_account_lease("lease-fence", "owner-a", ttl_seconds=60)
    order = store.register_order_with_intent(
        "lease-fenced-order", "BTCUSDT", "BUY", 1,
        account_key="lease-fence",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 1, "stop_loss": 90, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        lease_owner_id="owner-a",
    )
    with pytest.raises(RuntimeError, match="owner不匹配"):
        store.apply_event(
            order.order_id, event_id="lease-fence-submit",
            status="SUBMITTED", expected_version=0,
            account_key="lease-fence", lease_owner_id="owner-b",
        )
    assert store.get_order(order.order_id).status == "NEW"
    with pytest.raises(RuntimeError, match="owner不匹配"):
        store.save_account_snapshot(
            "lease-fence", {"balance": 199}, expected_version=0,
            lease_owner_id="owner-b",
        )
    assert store.load_account_snapshot("lease-fence") is None


def test_unscoped_legacy_order_writes_are_blocked_while_any_account_lease_is_active(tmp_path):
    store = make_store(tmp_path)
    assert store.acquire_account_lease("lease-fence", "owner-a")
    with pytest.raises(RuntimeError, match="必须提供account_key"):
        store.register_order("unscoped-legacy", "BTCUSDT", "BUY", 1)
    assert store.get_order("unscoped-legacy") is None


def test_account_lease_fences_atomic_partial_fill_commit(tmp_path):
    store = make_store(tmp_path)
    assert store.acquire_account_lease("lease-fill", "owner-a", ttl_seconds=60)
    store.save_account_snapshot(
        "lease-fill", {"balance": 200, "position": None},
        expected_version=0, lease_owner_id="owner-a",
    )
    order = store.register_order_with_intent(
        "lease-fill-order", "BTCUSDT", "BUY", 1,
        account_key="lease-fill",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 1, "stop_loss": 90, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        lease_owner_id="owner-a",
    )
    submitted = store.apply_event(
        order.order_id, event_id="lease-fill-submit", status="SUBMITTED",
        expected_version=0, account_key="lease-fill", lease_owner_id="owner-a",
    )
    with pytest.raises(RuntimeError, match="owner不匹配"):
        store.commit_account_partial_fill(
            "lease-fill", {"balance": 199, "position": {"quantity": 1}},
            expected_account_version=1, order_id=order.order_id,
            expected_order_version=submitted.version,
            fill_quantity=1, fill_price=100,
            event_id="lease-fill-atomic-event", lease_owner_id="owner-b",
        )
    assert store.get_order(order.order_id).filled_quantity == 0
    assert store.load_account_snapshot("lease-fill")["state"]["balance"] == 200


def test_expired_lease_cannot_be_bypassed_with_old_event_timestamp(tmp_path):
    store = make_store(tmp_path)
    order = register_account_open_order(
        store, "expired-lease-order", "BTCUSDT", 1, "expired-fence",
        created_at=1,
    )
    now = time.time()
    assert store.acquire_account_lease(
        "expired-fence", "owner-a", ttl_seconds=5, now=now - 20,
    )
    with pytest.raises(RuntimeError, match="owner不匹配"):
        store.apply_event(
            order.order_id, event_id="expired-lease-old-event",
            status="SUBMITTED", expected_version=0,
            event_time=2, account_key="expired-fence",
            lease_owner_id="owner-a",
        )
    assert store.get_order(order.order_id).status == "NEW"


def test_list_orders_filters_by_intent_account_but_keeps_legacy_orphans_visible(tmp_path):
    store = make_store(tmp_path)
    intent_a = {
        "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
        "quantity": 1, "stop_loss": 90, "take_profit": None,
        "is_altcoin": False, "short_approved": False,
    }
    intent_b = {
        "intent_type": "OPEN", "symbol": "ETHUSDT", "side": "long",
        "quantity": 2, "stop_loss": 1800, "take_profit": None,
        "is_altcoin": False, "short_approved": False,
    }
    store.register_order_with_intent(
        "account-a-order", "BTCUSDT", "BUY", 1,
        account_key="account-a", intent=intent_a,
    )
    store.register_order_with_intent(
        "account-b-order", "ETHUSDT", "BUY", 2,
        account_key="account-b", intent=intent_b,
    )
    store.register_order("legacy-orphan", "SOLUSDT", "BUY", 3)
    assert {x.order_id for x in store.list_orders(active_only=True, account_key="account-a")} == {
        "account-a-order", "legacy-orphan",
    }
    assert {x.order_id for x in store.list_orders(active_only=True, account_key="account-b")} == {
        "account-b-order", "legacy-orphan",
    }
    assert {x.order_id for x in store.list_orders(active_only=True)} == {
        "account-a-order", "account-b-order", "legacy-orphan",
    }


def test_order_registration_enforces_one_active_order_per_account_transactionally(tmp_path):
    store = make_store(tmp_path)
    intent = {
        "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
        "quantity": 1, "stop_loss": 90, "take_profit": None,
        "is_altcoin": False, "short_approved": False,
    }
    first = store.register_order_with_intent(
        "single-active-a1", "BTCUSDT", "BUY", 1,
        account_key="single-active-a", intent=intent,
    )
    assert first.status == "NEW"
    with pytest.raises(RuntimeError, match="未终结订单"):
        store.register_order_with_intent(
            "single-active-a2", "BTCUSDT", "BUY", 1,
            account_key="single-active-a", intent=intent,
        )
    # 不同账户有独立订单空间。
    other = store.register_order_with_intent(
        "single-active-b1", "BTCUSDT", "BUY", 1,
        account_key="single-active-b", intent=intent,
    )
    assert other.status == "NEW"
    assert store.get_order("single-active-a2") is None


def test_legacy_orphan_order_blocks_new_account_scoped_order_registration(tmp_path):
    store = make_store(tmp_path)
    store.register_order("legacy-blocker", "BTCUSDT", "BUY", 1)
    intent = {
        "intent_type": "OPEN", "symbol": "ETHUSDT", "side": "long",
        "quantity": 1, "stop_loss": 90, "take_profit": None,
        "is_altcoin": False, "short_approved": False,
    }
    with pytest.raises(RuntimeError, match="未终结订单"):
        store.register_order_with_intent(
            "new-account-order", "ETHUSDT", "BUY", 1,
            account_key="new-account", intent=intent,
        )


def test_legacy_order_registration_cannot_claim_account_without_intent(tmp_path):
    store = make_store(tmp_path)
    with pytest.raises(ValueError, match="register_order_with_intent"):
        store.register_order(
            "unowned-account-order", "BTCUSDT", "BUY", 1,
            account_key="paper-main",
        )
    assert store.get_order("unowned-account-order") is None


def test_paper_account_backup_verify_and_restore_to_new_path(tmp_path):
    source_path = tmp_path / "paper-source.sqlite3"
    backup_path = tmp_path / "backups" / "paper-backup.sqlite3"
    restored_path = tmp_path / "restored" / "paper-restored.sqlite3"
    store = PaperOrderStateStore(source_path)
    store.save_account_snapshot("backup-account", {"balance": 200, "position": None}, expected_version=0)
    store.register_order_with_intent(
        "backup-order", "BTCUSDT", "BUY", 0.1,
        account_key="backup-account",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 90, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
    )
    store.apply_event(
        "backup-order", event_id="backup-order-submit", status="SUBMITTED",
        expected_version=0, event_time=time.time(), account_key="backup-account",
    )

    backup_result = store.backup_to(backup_path)
    verified = PaperOrderStateStore.verify_backup(backup_path)
    restored = PaperOrderStateStore.restore_to_new_path(backup_path, restored_path)

    assert backup_result["valid"] is True
    assert verified["integrity_check"] == "ok"
    assert verified["account_count"] == 1
    assert verified["order_count"] == 1
    assert verified["intent_count"] == 1
    assert verified["event_count"] == 1
    assert restored.load_account_snapshot("backup-account")["state"] == {"balance": 200, "position": None}
    assert restored.get_order_for_account("backup-account", "backup-order").status == "SUBMITTED"
    assert restored.get_order_intent("backup-account", "backup-order")["intent_type"] == "OPEN"


def test_restore_refuses_backup_with_live_account_lease(tmp_path):
    store = PaperOrderStateStore(tmp_path / "leased-source.sqlite3")
    store.save_account_snapshot(
        "leased-account", {"balance": 200, "position": None},
        expected_version=0,
    )
    assert store.acquire_account_lease(
        "leased-account", "active-worker", ttl_seconds=60,
    )
    backup_path = tmp_path / "leased-backup.sqlite3"
    store.backup_to(backup_path)

    report = PaperOrderStateStore.verify_backup(backup_path)
    assert report["active_lease_count"] == 1
    with pytest.raises(RuntimeError, match="有效账户租约"):
        PaperOrderStateStore.restore_to_new_path(
            backup_path, tmp_path / "restored-leased.sqlite3",
        )


def test_paper_account_backup_refuses_overwrite_and_detects_corruption(tmp_path):
    store = PaperOrderStateStore(tmp_path / "paper-source.sqlite3")
    backup_path = tmp_path / "paper-backup.sqlite3"
    store.backup_to(backup_path)

    with pytest.raises(FileExistsError):
        store.backup_to(backup_path)

    corrupted = tmp_path / "corrupted.sqlite3"
    corrupted.write_bytes(b"not a sqlite database")
    with pytest.raises(ValueError, match="无法读取或结构损坏|integrity_check"):
        PaperOrderStateStore.verify_backup(corrupted)

    with pytest.raises(FileExistsError):
        PaperOrderStateStore.restore_to_new_path(backup_path, backup_path)


def test_account_scoped_fill_rejects_legacy_order_without_intent(tmp_path):
    store = make_store(tmp_path)
    store.save_account_snapshot(
        "legacy-write-account", {"balance": 200}, expected_version=0,
    )
    order = store.register_order(
        "legacy-write-order", "BTCUSDT", "BUY", 1, created_at=1,
    )
    submitted = store.apply_event(
        order.order_id, event_id="legacy-write-submit",
        status="SUBMITTED", expected_version=0, event_time=2,
    )

    with pytest.raises(RuntimeError, match="缺少有效账户intent"):
        store.commit_account_partial_fill(
            "legacy-write-account", {"balance": 199},
            expected_account_version=1,
            order_id=order.order_id,
            expected_order_version=submitted.version,
            fill_quantity=0.5,
            fill_price=100,
            event_id="legacy-write-fill",
            event_time=3,
        )

    assert store.get_order(order.order_id).status == "SUBMITTED"
    assert store.get_order(order.order_id).filled_quantity == 0
    assert store.load_account_snapshot("legacy-write-account")["state"] == {"balance": 200}
    assert len(store.list_events(order.order_id)) == 1


def test_account_scoped_order_mutations_reject_foreign_account_intents(tmp_path):
    store = make_store(tmp_path)
    intent = {
        "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
        "quantity": 1, "stop_loss": 90, "take_profit": None,
        "is_altcoin": False, "short_approved": False,
    }
    order = store.register_order_with_intent(
        "foreign-account-order", "BTCUSDT", "BUY", 1,
        account_key="account-a", intent=intent,
    )
    submitted = store.apply_event(
        order.order_id, event_id="foreign-account-submit",
        status="SUBMITTED", expected_version=0,
    )

    for operation in ("apply_event", "apply_fill", "partial_fill", "full_fill", "cancel"):
        if operation == "apply_event":
            with pytest.raises(RuntimeError, match="不属于当前账户"):
                store.apply_event(
                    order.order_id, event_id="foreign-account-event",
                    status="CANCEL_PENDING", expected_version=submitted.version,
                    account_key="account-b",
                )
        elif operation == "apply_fill":
            with pytest.raises(RuntimeError, match="不属于当前账户"):
                store.apply_fill(
                    order.order_id, event_id="foreign-account-fill",
                    fill_quantity=0.5, fill_price=100,
                    expected_version=submitted.version, account_key="account-b",
                )
        elif operation == "partial_fill":
            with pytest.raises(RuntimeError, match="不属于当前账户"):
                store.commit_account_partial_fill(
                    "account-b", {"balance": 199},
                    expected_account_version=0, order_id=order.order_id,
                    expected_order_version=submitted.version,
                    fill_quantity=0.5, fill_price=100,
                    event_id="foreign-account-partial-fill",
                )
        elif operation == "full_fill":
            with pytest.raises(RuntimeError, match="不属于当前账户"):
                store.commit_account_fill(
                    "account-b", {"balance": 199},
                    expected_account_version=0, order_id=order.order_id,
                    expected_order_version=submitted.version,
                    filled_quantity=1, average_fill_price=100,
                    event_id="foreign-account-full-fill",
                )
        else:
            pending = store.apply_event(
                order.order_id, event_id="foreign-account-owner-cancel-pending",
                status="CANCEL_PENDING", expected_version=submitted.version,
            )
            with pytest.raises(RuntimeError, match="不属于当前账户"):
                store.commit_account_cancel(
                    "account-b", {"balance": 200},
                    expected_account_version=0, order_id=order.order_id,
                    expected_order_version=pending.version,
                    event_id="foreign-account-cancel",
                )
            assert store.get_order(order.order_id).status == "CANCEL_PENDING"
            break

    assert store.load_account_snapshot("account-b") is None


def test_account_scoped_order_lookup_hides_foreign_and_legacy_orphan_orders(tmp_path):
    store = make_store(tmp_path)
    open_intent = {
        "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
        "quantity": 1, "stop_loss": 90, "take_profit": 120,
        "is_altcoin": False, "short_approved": False,
    }
    own = store.register_order_with_intent(
        "own-order", "BTCUSDT", "BUY", 1,
        account_key="account-a", intent=open_intent,
    )
    store.register_order_with_intent(
        "foreign-order", "BTCUSDT", "BUY", 1,
        account_key="account-b", intent=open_intent,
    )
    orphan = store.register_order("legacy-orphan", "BTCUSDT", "BUY", 1)

    assert store.get_order_for_account("account-a", own.order_id) == own
    assert store.get_order_for_account("account-a", "foreign-order") is None
    assert store.get_order_for_account("account-a", orphan.order_id) is None
    assert store.get_order("foreign-order") is not None
    assert store.get_order("legacy-orphan") is not None


def test_account_scoped_order_lookup_validates_account_and_order_id(tmp_path):
    store = make_store(tmp_path)
    with pytest.raises(ValueError, match="account_key"):
        store.get_order_for_account(" ", "some-order")
    with pytest.raises(ValueError, match="order_id"):
        store.get_order_for_account("account-a", " ")

def test_order_event_reads_are_scoped_to_the_intent_account(tmp_path):
    store = PaperOrderStateStore(tmp_path / "account-scoped-events.sqlite3")
    intent = {
        "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
        "quantity": 0.25, "stop_loss": 90000.0, "take_profit": 110000.0,
        "is_altcoin": False, "short_approved": False,
    }
    own = store.register_order_with_intent(
        "account-a-order", "BTCUSDT", "BUY", 0.25,
        account_key="account-a", intent=intent, created_at=10,
    )
    foreign = store.register_order_with_intent(
        "account-b-order", "BTCUSDT", "BUY", 0.25,
        account_key="account-b", intent=intent, created_at=11,
    )
    store.apply_event(
        own.order_id, event_id="account-a-submit", status="SUBMITTED",
        expected_version=0, event_time=12,
    )
    store.apply_event(
        foreign.order_id, event_id="account-b-submit", status="SUBMITTED",
        expected_version=0, event_time=13,
    )

    assert [event["event_id"] for event in store.list_events_for_account(
        "account-a", own.order_id
    )] == ["account-a-submit"]
    assert store.list_events_for_account("account-a", foreign.order_id) == []
    assert [event["event_id"] for event in store.list_events_for_account(
        "account-b", foreign.order_id
    )] == ["account-b-submit"]


def test_order_event_reads_reject_invalid_order_id(tmp_path):
    store = PaperOrderStateStore(tmp_path / "invalid-scoped-events.sqlite3")
    with pytest.raises(ValueError, match="order_id"):
        store.list_events_for_account("paper-main", " ")




def test_account_lease_allows_only_one_simultaneous_multiprocess_owner(tmp_path):
    import multiprocessing

    context = multiprocessing.get_context("spawn")
    database = str(tmp_path / "multiprocess-leases.sqlite3")
    # Initialize schema and WAL once before worker processes race on the lease.
    PaperOrderStateStore(database)
    barrier = context.Barrier(2)
    results = context.Queue()
    workers = [
        context.Process(
            target=_multiprocess_acquire_lease,
            args=(database, f"worker-{index}", barrier, results),
        )
        for index in range(2)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=20)
    try:
        assert all(not worker.is_alive() for worker in workers)
        assert [worker.exitcode for worker in workers] == [0, 0]
        outcomes = [results.get(timeout=3) for _ in workers]
        assert all(isinstance(value, bool) for _, value in outcomes)
        assert sum(value for _, value in outcomes) == 1
        lease = PaperOrderStateStore(database).get_account_lease(
            "multiprocess-account",
        )
        assert lease["owner_id"] in {owner for owner, _ in outcomes}
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join(timeout=2)
        results.close()
        results.join_thread()


@pytest.mark.parametrize(
    ("status", "expected_message"),
    [
        ("FILLED", "FILLED订单累计成交量必须等于订单数量"),
        ("PARTIALLY_FILLED", "PARTIALLY_FILLED订单成交量必须介于零与订单量之间"),
    ],
)
def test_backup_rejects_order_status_inconsistent_with_fill_quantity(
    tmp_path, status, expected_message,
):
    source = tmp_path / "source-semantic.sqlite3"
    backup = tmp_path / f"corrupt-{status.lower()}.sqlite3"
    store = PaperOrderStateStore(source)
    order = store.register_order_with_intent(
        "semantic-order", "BTCUSDT", "BUY", 0.1,
        account_key="semantic-account",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 90, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=1,
    )
    store.apply_event(
        order.order_id, event_id="semantic-submit", status="SUBMITTED",
        expected_version=0, event_time=2, account_key="semantic-account",
    )
    store.backup_to(backup)

    # Keep the event chain and order row mutually consistent while making the
    # fill/status semantics impossible. SQLite integrity_check alone cannot
    # detect this class of logically corrupt but structurally valid backup.
    with sqlite3.connect(backup) as db:
        db.execute(
            """UPDATE paper_orders
               SET status=?, updated_at=4, version=2 WHERE order_id=?""",
            (status, order.order_id),
        )
        db.execute(
            """INSERT INTO paper_order_events
               (event_id, order_id, payload_hash, from_status, to_status, created_at)
               VALUES ('semantic-final', ?, ?, 'SUBMITTED', ?, 4)""",
            (order.order_id, "a" * 64, status),
        )
        db.commit()

    with pytest.raises(ValueError, match=expected_message):
        PaperOrderStateStore.verify_backup(backup)


def test_backup_rejects_position_detached_from_open_order_ledger(tmp_path):
    source = tmp_path / "position-source.sqlite3"
    backup = tmp_path / "position-backup.sqlite3"
    store = PaperOrderStateStore(source)
    store.save_account_snapshot(
        "position-account", {"balance": 199, "position": None},
        expected_version=0,
    )
    order = store.register_order_with_intent(
        "position-open-order", "BTCUSDT", "BUY", 0.1,
        account_key="position-account",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 90, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=1,
    )
    store.apply_event(
        order.order_id, event_id="position-order-submit", status="SUBMITTED",
        expected_version=0, event_time=2, account_key="position-account",
    )
    store.backup_to(backup)
    with sqlite3.connect(backup) as db:
        db.execute(
            """UPDATE paper_account_snapshots SET payload_json=?
               WHERE account_key='position-account'""",
            (json.dumps({
                "balance": 199,
                "position": {
                    "symbol": "BTCUSDT", "side": "long",
                    "quantity": 0.1, "realized_quantity": 0,
                    "is_altcoin": False, "stop_loss": 90,
                    "take_profit": None, "entry_price": 100,
                    "entry_order_id": "position-open-order",
                    "close_order_id": None,
                    "close_order_filled_quantity": 0,
                },
            }),),
        )
        db.commit()

    with pytest.raises(ValueError, match="备份持仓与开仓订单/intent成交参数不一致"):
        PaperOrderStateStore.verify_backup(backup)


def test_backup_rejects_position_detached_from_close_order_fill_ledger(tmp_path):
    source = tmp_path / "close-position-source.sqlite3"
    backup = tmp_path / "close-position-backup.sqlite3"
    store = PaperOrderStateStore(source)
    store.save_account_snapshot(
        "close-position-account", {"balance": 199, "position": None},
        expected_version=0,
    )
    order = store.register_order_with_intent(
        "position-close-order", "BTCUSDT", "SELL", 0.1,
        account_key="close-position-account",
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "reason": "manual",
            "position_identity": "position-identity",
        },
        created_at=1,
    )
    store.apply_event(
        order.order_id, event_id="position-close-submit", status="SUBMITTED",
        expected_version=0, event_time=2, account_key="close-position-account",
    )
    store.backup_to(backup)
    with sqlite3.connect(backup) as db:
        db.execute(
            """UPDATE paper_account_snapshots SET payload_json=?
               WHERE account_key='close-position-account'""",
            (json.dumps({
                "balance": 199,
                "position": {
                    "position_id": "position-identity",
                    "symbol": "BTCUSDT", "side": "long",
                    "quantity": 0.05, "realized_quantity": 0.05,
                    "entry_order_id": None,
                    "close_order_id": "position-close-order",
                    "close_order_filled_quantity": 0.05,
                },
            }),),
        )
        db.commit()

    with pytest.raises(ValueError, match="备份持仓与平仓订单/intent身份或累计成交量不一致"):
        PaperOrderStateStore.verify_backup(backup)


def test_backup_accepts_consistent_partially_filled_open_position(tmp_path):
    source = tmp_path / "valid-position-source.sqlite3"
    backup = tmp_path / "valid-position-backup.sqlite3"
    store = PaperOrderStateStore(source)
    trader = PaperTrader(
        initial_balance=200, state_store=store,
        account_key="valid-position-account",
        fee_rate=0.001, slippage_rate=0.001,
    )
    order = store.register_order_with_intent(
        "valid-position-open", "BTCUSDT", "BUY", 0.1,
        account_key="valid-position-account",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 90, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=1,
    )
    submitted = store.apply_event(
        order.order_id, event_id="valid-position-submit",
        status="SUBMITTED", expected_version=0, event_time=2,
        account_key="valid-position-account",
    )
    fill = trader.apply_partial_open_fill(
        order.order_id, 0.05, 100,
        expected_order_version=submitted.version,
        event_id="valid-position-fill", stop_loss=90, event_time=3,
    )
    assert fill["status"] == "partially_filled"
    assert fill["position"].quantity == pytest.approx(0.05)

    result = store.backup_to(backup)
    verified = PaperOrderStateStore.verify_backup(backup)
    assert result["valid"] is True
    assert verified["valid"] is True
    assert verified["account_count"] == 1
    assert verified["order_count"] == 1

def test_paper_partial_fill_and_unified_pyramid_state_commit_atomically_and_replay(tmp_path):
    store, ledger, pyramid, kwargs = setup_integrated_pyramid_order(tmp_path)
    result = store.commit_account_partial_fill(**kwargs)
    assert result["idempotent_replay"] is False
    assert result["unified_pyramid"]["status"] == "success"
    assert result["order"].status == "PARTIALLY_FILLED"
    assert pyramid.get_position("base-btc-position")["quantity"] == pytest.approx(1.05)
    assert pyramid.get_position("base-btc-position")["version"] == 1
    assert ledger.snapshot()["cash"]["USDT"]["balance"] == "199.99"
    assert float(ledger.snapshot()["cash"]["USDT"]["reserved"]) == pytest.approx(105.5)
    replay = store.commit_account_partial_fill(**kwargs)
    assert replay["idempotent_replay"] is True
    assert pyramid.get_position("base-btc-position")["version"] == 1
    assert ledger.snapshot()["cash"]["USDT"]["balance"] == "199.99"
    with ledger._connect() as db:
        assert db.execute("SELECT COUNT(*) FROM portfolio_trend_pyramid_fills").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM portfolio_events WHERE event_id=?",
                          (kwargs["event_id"],)).fetchone()[0] == 1


def test_paper_order_failure_rolls_back_unified_pyramid_cash_fill_and_audit(tmp_path):
    store, ledger, pyramid, kwargs = setup_integrated_pyramid_order(tmp_path)
    without_unified = dict(kwargs)
    without_unified.pop("unified_pyramid_ledger")
    without_unified.pop("unified_pyramid_fill")
    with pytest.raises(RuntimeError, match="cannot settle without unified portfolio risk transaction"):
        store.commit_account_partial_fill(**without_unified)
    assert pyramid.get_position("base-btc-position")["version"] == 0
    kwargs = {**kwargs, "event_id": "injected-pyramid-failure"}
    kwargs["unified_pyramid_fill"] = {
        **kwargs["unified_pyramid_fill"],
        "event_id": "injected-pyramid-failure",
        "fill_id": "injected-pyramid-failure",
    }
    with store._connect() as db:
        db.execute("""CREATE TRIGGER fail_paper_pyramid_event
            BEFORE INSERT ON paper_order_events
            WHEN NEW.event_id='injected-pyramid-failure'
            BEGIN SELECT RAISE(ABORT, 'injected paper event failure'); END;""")
    with pytest.raises(sqlite3.IntegrityError, match="injected paper event failure"):
        store.commit_account_partial_fill(**kwargs)
    assert pyramid.get_position("base-btc-position")["version"] == 0
    assert pyramid.get_position("base-btc-position")["quantity"] == pytest.approx(1)
    assert ledger.snapshot()["cash"]["USDT"]["balance"] == "200"
    assert float(ledger.snapshot()["cash"]["USDT"]["reserved"]) == pytest.approx(100)
    assert store.load_account_snapshot("integrated-pyramid-account")["version"] == 1
    assert store.get_order("integrated-pyramid-order").status == "SUBMITTED"
    with ledger._connect() as db:
        assert db.execute("SELECT COUNT(*) FROM portfolio_trend_pyramid_fills").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM portfolio_pyramid_risk_audits").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM portfolio_events WHERE event_id='injected-pyramid-failure'").fetchone()[0] == 0



def test_concurrent_paper_pyramid_fills_allow_only_one_atomic_commit(tmp_path):
    store, ledger, pyramid, base_kwargs = setup_integrated_pyramid_order(tmp_path)
    barrier = threading.Barrier(2)
    outcomes = []

    def worker(event_id):
        kwargs = dict(base_kwargs)
        kwargs["event_id"] = event_id
        kwargs["unified_pyramid_fill"] = {
            **base_kwargs["unified_pyramid_fill"],
            "event_id": event_id, "fill_id": event_id,
        }
        barrier.wait(timeout=5)
        try:
            result = store.commit_account_partial_fill(**kwargs)
            outcomes.append(("success", result))
        except RuntimeError as error:
            outcomes.append(("conflict", str(error)))

    threads = [
        threading.Thread(target=worker, args=("concurrent-pyramid-a",)),
        threading.Thread(target=worker, args=("concurrent-pyramid-b",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert all(not thread.is_alive() for thread in threads)
    assert [kind for kind, _ in outcomes].count("success") == 1
    assert [kind for kind, _ in outcomes].count("conflict") == 1
    assert pyramid.get_position("base-btc-position")["version"] == 1
    assert pyramid.get_position("base-btc-position")["quantity"] == pytest.approx(1.05)
    assert float(ledger.snapshot()["cash"]["USDT"]["reserved"]) == pytest.approx(105.5)
    with ledger._connect() as db:
        assert db.execute("SELECT COUNT(*) FROM portfolio_trend_pyramid_fills").fetchone()[0] == 1


def test_atomic_full_fill_rolls_back_snapshot_order_event_and_evidence_on_evidence_failure(tmp_path):
    store = make_store(tmp_path)
    store.save_account_snapshot("full-rollback", {"balance": 200}, expected_version=0)
    register_account_open_order(
        store, "full-rollback-order", "BTCUSDT", 1, "full-rollback", created_at=1,
    )
    store.apply_event(
        "full-rollback-order", event_id="full-rollback-submit",
        status="SUBMITTED", event_time=2,
    )
    with store._connect() as db:
        db.execute(
            """CREATE TRIGGER fail_full_fill_evidence
               BEFORE INSERT ON paper_fill_evidence
               WHEN NEW.event_id='full-evidence-fail'
               BEGIN SELECT RAISE(ABORT, 'injected full evidence failure'); END"""
        )
    with pytest.raises(sqlite3.IntegrityError, match="injected full evidence failure"):
        store.commit_account_fill(
            "full-rollback", {"balance": 199},
            expected_account_version=1,
            order_id="full-rollback-order", expected_order_version=1,
            filled_quantity=1, average_fill_price=100,
            fill_fee=0.1, event_id="full-evidence-fail", event_time=3,
        )
    assert store.load_account_snapshot("full-rollback")["version"] == 1
    assert store.load_account_snapshot("full-rollback")["state"] == {"balance": 200}
    assert store.get_order("full-rollback-order").status == "SUBMITTED"
    assert len(store.list_events("full-rollback-order")) == 1
    with store._connect() as db:
        assert db.execute(
            "SELECT COUNT(*) FROM paper_fill_evidence WHERE event_id='full-evidence-fail'"
        ).fetchone()[0] == 0


@pytest.mark.parametrize("registration", ["regular", "atomic"])
@pytest.mark.parametrize("mutation", [
    "missing_market_regime",
    "missing_market_regime_version",
    "missing_arrival_mid_price",
    "missing_orderbook_timestamp",
    "future_orderbook_timestamp",
    "notional_mismatch",
])
def test_v2_open_intent_requires_complete_consistent_decision_evidence(
    tmp_path, registration, mutation,
):
    store = make_store(tmp_path)
    intent = {
        "intent_type": "OPEN", "intent_schema_version": 2,
        "symbol": "BTCUSDT", "side": "long", "quantity": 0.1,
        "stop_loss": 90000, "take_profit": None,
        "is_altcoin": False, "short_approved": False,
        "target_notional_quote": "9000",
        "notional_quote_asset": "USDT",
        "notional_reference_price": "90000",
        "notional_reference_price_kind": "arrival_mid",
        "notional_reference_timestamp_ms": 1700000000000,
        "notional_calculation_version": 1,
        "decision_timestamp": 1700000000,
        "decision_timestamp_unit": "s",
        "arrival_mid_price": 90000,
        "market_regime": "trend_normal",
        "market_regime_version": "market_regime_v1",
        "orderbook_snapshot_timestamp": 1700000000000,
        "orderbook_snapshot_timestamp_unit": "ms",
        "orderbook_snapshot_age_ms": 0,
        "spread_bps": 2,
        "bid_depth_usdt": 10000,
        "ask_depth_usdt": 10000,
        "decision_context_version": 1,
    }
    if mutation == "missing_market_regime":
        intent.pop("market_regime")
    elif mutation == "missing_market_regime_version":
        intent.pop("market_regime_version")
    elif mutation == "missing_arrival_mid_price":
        intent.pop("arrival_mid_price")
    elif mutation == "missing_orderbook_timestamp":
        intent.pop("orderbook_snapshot_timestamp")
    elif mutation == "future_orderbook_timestamp":
        intent["orderbook_snapshot_timestamp"] += 3
    elif mutation == "notional_mismatch":
        intent["target_notional_quote"] = "9000.01"

    with pytest.raises(ValueError, match="OPEN v2"):
        if registration == "regular":
            store.register_order_with_intent(
                "invalid-v2-order", "BTCUSDT", "BUY", 0.1,
                account_key="paper-v2-invalid", intent=intent, created_at=10,
            )
        else:
            store.register_open_order_with_intent(
                "invalid-v2-order", "BTCUSDT", "BUY", 0.1,
                account_key="paper-v2-invalid", intent=intent,
                expected_account_version=0, created_at=10,
            )


def test_atomic_funding_settlement_updates_snapshot_event_and_cursor(tmp_path):
    store = make_store(tmp_path)
    store.save_account_snapshot("funding-ledger", _funding_account_state(1000, 1_800_000_000_000 - 1000), expected_version=0)

    result = store.commit_funding_settlement(
        "funding-ledger",
        _funding_account_state(999.8, 1_800_000_000_000, -0.2),
        expected_account_version=1,
        symbol="BTCUSDT",
        funding_timestamp_ms=1_800_000_000_000,
        funding_rate="0.001",
        mark_price="100",
        signed_position_quantity="2",
        expected_cursor_timestamp_ms=None,
    )

    assert result["status"] == "success"
    assert result["cashflow"] == "-0.200"
    assert result["account_version"] == 2
    assert result["account_state"]["balance"] == 999.8
    assert result["account_state"]["account_risk"]["last_equity"] == 999.8
    assert result["account_state"]["account_risk"]["daily_net_pnl"] == -0.2
    assert result["account_state"]["account_risk"]["consecutive_losses"] == 1
    event_id = "paper:funding-ledger:binance:futures:funding:BTCUSDT:1800000000000"
    event = store.get_funding_event(event_id)
    assert event["cashflow"] == "-0.200"
    assert event["signed_position_quantity"] == "2"
    assert result["ledger_version"] == 1
    assert result["cumulative_funding_cashflow"] == "-0.200"
    assert store.get_funding_ledger_state("funding-ledger")["ledger_version"] == 1
    ledger_entries = store.list_funding_ledger_entries("funding-ledger")
    assert len(ledger_entries) == 1
    assert ledger_entries[0]["event_id"] == event_id
    assert ledger_entries[0]["cumulative_cashflow"] == "-0.200"
    assert store.get_funding_cursor("funding-ledger", "BTCUSDT")["last_funding_timestamp_ms"] == 1_800_000_000_000

    replay = store.commit_funding_settlement(
        "funding-ledger",
        _funding_account_state(999.6, 1_800_000_000_000, -0.4),
        expected_account_version=2,
        symbol="BTCUSDT",
        funding_timestamp_ms=1_800_000_000_000,
        funding_rate="0.001",
        mark_price="100",
        signed_position_quantity="2",
        expected_cursor_timestamp_ms=1_800_000_000_000,
    )
    assert replay["status"] == "duplicate"
    assert replay["account_version"] == 2
    assert replay["account_state"]["balance"] == 999.8
    assert replay["account_state"]["account_risk"]["last_equity"] == 999.8
    assert replay["account_state"]["account_risk"]["daily_net_pnl"] == -0.2
    assert store.load_account_snapshot("funding-ledger")["version"] == 2


def test_funding_settlement_pauses_ledger_when_fill_shares_unix_second(tmp_path):
    store = make_store(tmp_path)
    funding_timestamp_ms = int(time.time()) * 1000 - 1000
    fill_timestamp = funding_timestamp_ms / 1000
    store.save_account_snapshot(
        "funding-same-second",
        _funding_account_state(1000, funding_timestamp_ms - 1000),
        expected_version=0,
    )
    order = store.register_order_with_intent(
        "same-second-fill", "ETHUSDT", "BUY", 1,
        account_key="funding-same-second",
        intent={
            "intent_type": "OPEN", "symbol": "ETHUSDT", "side": "long",
            "quantity": 1, "stop_loss": 95, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=fill_timestamp - 10,
    )
    submitted = store.apply_event(
        order.order_id, event_id="same-second-submit",
        status="SUBMITTED", expected_version=order.version,
    )
    later_cursor_timestamp_ms = funding_timestamp_ms + 8 * 60 * 60 * 1000
    with store._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """INSERT INTO paper_funding_cursors
               (account_key, symbol, last_funding_timestamp_ms, status, updated_at)
               VALUES (?, 'BTCUSDT', ?, 'healthy', ?)""",
            ("funding-same-second", later_cursor_timestamp_ms, fill_timestamp),
        )
        db.execute(
            """UPDATE paper_orders SET status='FILLED', filled_quantity=1,
               average_fill_price=100, updated_at=?, version=version+1
               WHERE order_id=? AND version=?""",
            (fill_timestamp, order.order_id, submitted.version),
        )
        db.execute(
            """INSERT INTO paper_order_events
               (event_id, order_id, payload_hash, from_status, to_status, created_at)
               VALUES (?, ?, ?, 'SUBMITTED', 'FILLED', ?)""",
            ("same-second-fill-event", order.order_id, "test-hash", fill_timestamp),
        )
        db.execute(
            """INSERT INTO paper_fill_evidence
               (event_id, order_id, account_key, fill_quantity, fill_price,
                fee, fill_timestamp, decision_context_json, fill_time_basis, created_at)
               VALUES (?, ?, ?, 1, 100, 0, ?, '{}',
                       'paper_engine_event_time_seconds', ?)""",
            ("same-second-fill-event", order.order_id, "funding-same-second",
             fill_timestamp, fill_timestamp),
        )
        db.commit()

    result = store.commit_funding_settlement(
        "funding-same-second",
        _funding_account_state(999.8, funding_timestamp_ms, -0.2),
        expected_account_version=1,
        symbol="BTCUSDT",
        funding_timestamp_ms=funding_timestamp_ms,
        funding_rate="0.001",
        mark_price="100",
        signed_position_quantity="2",
        expected_cursor_timestamp_ms=later_cursor_timestamp_ms,
    )
    assert result["status"] == "reconciliation_required"
    assert result["reason"] == (
        "funding_timestamp_shares_unresolvable_unix_second_with_paper_fill"
    )
    ledger = store.get_funding_ledger_state("funding-same-second")
    assert ledger["ledger_version"] == 0
    assert ledger["status"] == "reconciliation_required"
    cursor = store.get_funding_cursor("funding-same-second", "BTCUSDT")
    assert cursor["status"] == "reconciliation_required"
    assert cursor["last_funding_timestamp_ms"] == later_cursor_timestamp_ms
    assert store.get_funding_event(
        "paper:funding-same-second:binance:futures:funding:BTCUSDT:1800000000000"
    ) is None
    assert store.load_account_snapshot("funding-same-second")["version"] == 1


def test_funding_settlement_pauses_late_event_after_later_paper_fill(tmp_path):
    store = make_store(tmp_path)
    funding_timestamp_ms = int(time.time()) * 1000 - 1000
    fill_timestamp = funding_timestamp_ms / 1000 + 1
    store.save_account_snapshot(
        "funding-late-fill",
        _funding_account_state(1000, funding_timestamp_ms - 1000),
        expected_version=0,
    )
    order = store.register_order_with_intent(
        "later-fill", "ETHUSDT", "BUY", 1,
        account_key="funding-late-fill",
        intent={
            "intent_type": "OPEN", "symbol": "ETHUSDT", "side": "long",
            "quantity": 1, "stop_loss": 95, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=fill_timestamp - 10,
    )
    submitted = store.apply_event(
        order.order_id, event_id="later-fill-submit",
        status="SUBMITTED", expected_version=order.version,
    )
    with store._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """UPDATE paper_orders SET status='FILLED', filled_quantity=1,
               average_fill_price=100, updated_at=?, version=version+1
               WHERE order_id=? AND version=?""",
            (fill_timestamp, order.order_id, submitted.version),
        )
        db.execute(
            """INSERT INTO paper_order_events
               (event_id, order_id, payload_hash, from_status, to_status, created_at)
               VALUES (?, ?, ?, 'SUBMITTED', 'FILLED', ?)""",
            ("later-fill-event", order.order_id, "late-test-hash", fill_timestamp),
        )
        db.execute(
            """INSERT INTO paper_fill_evidence
               (event_id, order_id, account_key, fill_quantity, fill_price,
                fee, fill_timestamp, decision_context_json, fill_time_basis, created_at)
               VALUES (?, ?, ?, 1, 100, 0, ?, '{}',
                       'paper_engine_event_time_seconds', ?)""",
            ("later-fill-event", order.order_id, "funding-late-fill",
             fill_timestamp, fill_timestamp),
        )
        db.commit()

    result = store.commit_funding_settlement(
        "funding-late-fill",
        _funding_account_state(999.8, funding_timestamp_ms, -0.2),
        expected_account_version=1,
        symbol="BTCUSDT",
        funding_timestamp_ms=funding_timestamp_ms,
        funding_rate="0.001",
        mark_price="100",
        signed_position_quantity="2",
        expected_cursor_timestamp_ms=None,
    )
    assert result["status"] == "reconciliation_required"
    assert result["reason"] == "funding_event_arrived_after_later_paper_fill"
    assert store.get_funding_ledger_state("funding-late-fill")["status"] == (
        "reconciliation_required"
    )
    assert store.get_funding_cursor(
        "funding-late-fill", "BTCUSDT"
    )["status"] == "reconciliation_required"
    assert store.load_account_snapshot("funding-late-fill")["version"] == 1


def test_funding_ledger_transaction_verifier_keeps_caller_transaction_open(tmp_path):
    store = make_store(tmp_path)
    with store._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        verified = store._verify_funding_ledger_head_in_transaction(
            db, "funding-transaction-check"
        )
        assert db.in_transaction
        assert verified == {
            "account_key": "funding-transaction-check",
            "ledger_version": 0,
            "cumulative_cashflow": "0",
            "status": "healthy",
        }
        db.rollback()


def test_funding_ledger_head_verification_checks_immutable_event_prefixes(tmp_path):
    store = make_store(tmp_path)
    store.save_account_snapshot(
        "funding-head-check",
        _funding_account_state(1000, 1_800_000_000_000 - 1000),
        expected_version=0,
    )
    result = store.commit_funding_settlement(
        "funding-head-check",
        _funding_account_state(999.8, 1_800_000_000_000, -0.2),
        expected_account_version=1,
        symbol="BTCUSDT",
        funding_timestamp_ms=1_800_000_000_000,
        funding_rate="0.001",
        mark_price="100",
        signed_position_quantity="2",
        expected_cursor_timestamp_ms=None,
    )
    verified = store.verify_funding_ledger_head("funding-head-check")
    assert verified == {
        "account_key": "funding-head-check",
        "ledger_version": 1,
        "cumulative_cashflow": "-0.200",
        "status": "healthy",
    }

    with sqlite3.connect(store.database_path) as db:
        trigger_names = [
            row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger' "
                "AND tbl_name='paper_funding_ledger_entries'"
            )
        ]
        for trigger_name in trigger_names:
            db.execute(f'DROP TRIGGER "{trigger_name}"')
        db.execute(
            "UPDATE paper_funding_ledger_entries SET cumulative_cashflow='-0.199' "
            "WHERE account_key=? AND ledger_version=1",
            ("funding-head-check",),
        )

    with pytest.raises(RuntimeError, match="前缀累计金额"):
        store.verify_funding_ledger_head("funding-head-check")


def test_funding_ledger_head_rejects_event_payload_hash_mismatch(tmp_path):
    store = make_store(tmp_path)
    account_key = "funding-event-hash-mismatch"
    symbol = "BTCUSDT"
    timestamp_ms = 1_800_000_000_000
    event_id = (
        f"paper:{account_key}:binance:futures:funding:{symbol}:{timestamp_ms}"
    )
    with store._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """INSERT INTO paper_funding_events
               (event_id, account_key, symbol, funding_timestamp_ms, funding_rate,
                mark_price, signed_position_quantity, cashflow, payload_hash, created_at)
               VALUES (?, ?, ?, ?, '0.001', '100', '1', '-0.1', 'invalid-hash', ?)""",
            (event_id, account_key, symbol, timestamp_ms, time.time()),
        )
        db.execute(
            """INSERT INTO paper_funding_ledger_entries
               (event_id, account_key, ledger_version, cumulative_cashflow, created_at)
               VALUES (?, ?, 1, '-0.1', ?)""",
            (event_id, account_key, time.time()),
        )
        db.execute(
            """INSERT INTO paper_funding_ledger_accounts
               (account_key, ledger_version, cumulative_cashflow, status, updated_at)
               VALUES (?, 1, '-0.1', 'healthy', ?)""",
            (account_key, time.time()),
        )
        db.commit()

    with pytest.raises(RuntimeError, match="payload哈希"):
        store.verify_funding_ledger_head(account_key)


def test_funding_ledger_head_rejects_cashflow_formula_mismatch(tmp_path):
    store = make_store(tmp_path)
    account_key = "funding-event-cashflow-mismatch"
    symbol = "BTCUSDT"
    timestamp_ms = 1_800_000_000_000
    event_id = (
        f"paper:{account_key}:binance:futures:funding:{symbol}:{timestamp_ms}"
    )
    normalized = {
        "account_key": account_key,
        "symbol": symbol,
        "funding_timestamp_ms": timestamp_ms,
        "funding_rate": "0.001",
        "mark_price": "100",
        "signed_position_quantity": "1",
        "cashflow": "-0.2",
    }
    payload_hash = hashlib.sha256(
        json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    with store._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """INSERT INTO paper_funding_events
               (event_id, account_key, symbol, funding_timestamp_ms, funding_rate,
                mark_price, signed_position_quantity, cashflow, payload_hash, created_at)
               VALUES (?, ?, ?, ?, '0.001', '100', '1', '-0.2', ?, ?)""",
            (event_id, account_key, symbol, timestamp_ms, payload_hash, time.time()),
        )
        db.execute(
            """INSERT INTO paper_funding_ledger_entries
               (event_id, account_key, ledger_version, cumulative_cashflow, created_at)
               VALUES (?, ?, 1, '-0.2', ?)""",
            (event_id, account_key, time.time()),
        )
        db.execute(
            """INSERT INTO paper_funding_ledger_accounts
               (account_key, ledger_version, cumulative_cashflow, status, updated_at)
               VALUES (?, 1, '-0.2', 'healthy', ?)""",
            (account_key, time.time()),
        )
        db.commit()

    with pytest.raises(RuntimeError, match="现金流与费率"):
        store.verify_funding_ledger_head(account_key)


def test_funding_ledger_head_verification_rejects_orphan_events(tmp_path):
    store = make_store(tmp_path)
    with sqlite3.connect(store.database_path) as db:
        db.execute(
            "INSERT INTO paper_funding_events "
            "(event_id, account_key, symbol, funding_timestamp_ms, funding_rate, "
            "mark_price, signed_position_quantity, cashflow, payload_hash, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("orphan", "funding-orphan", "BTCUSDT", 1800000000000,
             "0", "1", "0", "0", "hash", time.time()),
        )
    with pytest.raises(RuntimeError, match="head缺失"):
        store.verify_funding_ledger_head("funding-orphan")


def test_funding_settlement_rejects_payload_conflict_and_cursor_gap(tmp_path):
    store = make_store(tmp_path)
    store.save_account_snapshot("funding-conflict", _funding_account_state(1000, 1_800_000_000_000 - 1000), expected_version=0)
    args = dict(
        account_key="funding-conflict",
        account_state=_funding_account_state(999.8, 1_800_000_000_000, -0.2),
        expected_account_version=1,
        symbol="ETHUSDT",
        funding_timestamp_ms=1_800_000_000_000,
        funding_rate="0.001",
        mark_price="100",
        signed_position_quantity="2",
        expected_cursor_timestamp_ms=None,
    )
    store.commit_funding_settlement(**args)
    with pytest.raises(RuntimeError, match="内容冲突"):
        store.commit_funding_settlement(
            **{**args, "funding_rate": "0.002",
               "account_state": _funding_account_state(999.6, 1_800_000_000_000, -0.4)}
        )
    with pytest.raises(RuntimeError, match="游标版本冲突"):
        store.commit_funding_settlement(
            **{**args, "funding_timestamp_ms": 1_800_000_008_000,
               "expected_cursor_timestamp_ms": None,
               "account_state": _funding_account_state(999.6, 1_800_000_008_000, -0.2)}
        )
    assert store.load_account_snapshot("funding-conflict")["version"] == 2


def test_funding_settlement_balance_mismatch_rolls_back_everything(tmp_path):
    store = make_store(tmp_path)
    store.save_account_snapshot("funding-rollback", _funding_account_state(1000, 1_800_000_000_000 - 1000), expected_version=0)
    with pytest.raises(ValueError, match="余额与资金费现金流不一致"):
        store.commit_funding_settlement(
            "funding-rollback", _funding_account_state(999, 1_800_000_000_000, -0.2),
            expected_account_version=1, symbol="BTCUSDT",
            funding_timestamp_ms=1_800_000_000_000,
            funding_rate="0.001", mark_price="100",
            signed_position_quantity="2", expected_cursor_timestamp_ms=None,
        )
    assert store.load_account_snapshot("funding-rollback")["version"] == 1
    assert store.get_funding_event("paper:funding-ledger:binance:futures:funding:BTCUSDT:1800000000000") is None
    assert store.get_funding_cursor("funding-rollback", "BTCUSDT") is None


def test_funding_settlement_short_position_receives_positive_funding_cashflow(tmp_path):
    store = make_store(tmp_path)
    store.save_account_snapshot("funding-short", _funding_account_state(1000, 1_800_000_000_000 - 1000), expected_version=0)
    result = store.commit_funding_settlement(
        "funding-short", _funding_account_state(1000.2, 1_800_000_000_000, 0.2),
        expected_account_version=1, symbol="BTCUSDT",
        funding_timestamp_ms=1_800_000_000_000,
        funding_rate="0.001", mark_price="100",
        signed_position_quantity="-2", expected_cursor_timestamp_ms=None,
    )
    assert result["cashflow"] == "0.200"
    assert result["account_state"]["balance"] == 1000.2
    assert result["account_state"]["account_risk"]["last_equity"] == 1000.2
    assert result["account_state"]["account_risk"]["daily_net_pnl"] == 0.2


def test_funding_settlement_rejects_missing_or_inconsistent_risk_snapshot(tmp_path):
    store = make_store(tmp_path)
    timestamp_ms = 1_800_000_000_000
    store.save_account_snapshot(
        "funding-risk-invalid",
        _funding_account_state(1000, timestamp_ms - 1000),
        expected_version=0,
    )
    args = dict(
        account_key="funding-risk-invalid",
        expected_account_version=1,
        symbol="BTCUSDT",
        funding_timestamp_ms=timestamp_ms,
        funding_rate="0.001",
        mark_price="100",
        signed_position_quantity="2",
        expected_cursor_timestamp_ms=None,
    )
    with pytest.raises(RuntimeError, match="风险快照缺失"):
        store.commit_funding_settlement(
            **args, account_state={"balance": 999.8}
        )
    invalid = _funding_account_state(999.8, timestamp_ms, -0.1)
    with pytest.raises(ValueError, match="风险权益或日内盈亏"):
        store.commit_funding_settlement(**args, account_state=invalid)
    assert store.load_account_snapshot("funding-risk-invalid")["version"] == 1
    assert store.get_funding_event(
        "paper:funding-risk-invalid:binance:futures:funding:BTCUSDT:1800000000000"
    ) is None
    assert store.get_funding_cursor("funding-risk-invalid", "BTCUSDT") is None


def test_funding_settlement_rejects_risk_day_and_loss_streak_mutation(tmp_path):
    store = make_store(tmp_path)
    timestamp_ms = 1_800_000_000_000
    store.save_account_snapshot(
        "funding-risk-mutation",
        _funding_account_state(1000, timestamp_ms - 1000),
        expected_version=0,
    )
    invalid = _funding_account_state(999.8, timestamp_ms, -0.2)
    invalid["account_risk"]["consecutive_losses"] = 0
    with pytest.raises(RuntimeError, match="亏损计数被改变"):
        store.commit_funding_settlement(
            "funding-risk-mutation", invalid,
            expected_account_version=1, symbol="BTCUSDT",
            funding_timestamp_ms=timestamp_ms, funding_rate="0.001",
            mark_price="100", signed_position_quantity="2",
            expected_cursor_timestamp_ms=None,
        )
    assert store.load_account_snapshot("funding-risk-mutation")["version"] == 1
    assert store.get_funding_event(
        "paper:funding-risk-mutation:binance:futures:funding:BTCUSDT:1800000000000"
    ) is None



def test_funding_ledger_sequence_is_account_scoped_across_symbols(tmp_path):
    store = make_store(tmp_path)
    timestamp_ms = 1_800_000_000_000
    store.save_account_snapshot(
        "funding-multi-symbol",
        _funding_account_state(1000, timestamp_ms - 1000),
        expected_version=0,
    )
    first = store.commit_funding_settlement(
        "funding-multi-symbol",
        _funding_account_state(999.8, timestamp_ms, -0.2),
        expected_account_version=1, symbol="BTCUSDT",
        funding_timestamp_ms=timestamp_ms, funding_rate="0.001",
        mark_price="100", signed_position_quantity="2",
        expected_cursor_timestamp_ms=None,
    )
    second = store.commit_funding_settlement(
        "funding-multi-symbol",
        _funding_account_state(999.6, timestamp_ms, -0.4),
        expected_account_version=2, symbol="ETHUSDT",
        funding_timestamp_ms=timestamp_ms, funding_rate="0.001",
        mark_price="100", signed_position_quantity="2",
        expected_cursor_timestamp_ms=None,
    )
    assert first["ledger_version"] == 1
    assert second["ledger_version"] == 2
    assert second["cumulative_funding_cashflow"] == "-0.400"
    state = store.get_funding_ledger_state("funding-multi-symbol")
    assert state["ledger_version"] == 2
    assert state["cumulative_cashflow"] == "-0.400"
    entries = store.list_funding_ledger_entries("funding-multi-symbol")
    assert [entry["ledger_version"] for entry in entries] == [1, 2]
    assert [entry["symbol"] for entry in entries] == ["BTCUSDT", "ETHUSDT"]



def test_mark_funding_ledger_reconciliation_required_pauses_account_and_cursors(tmp_path):
    store = make_store(tmp_path)
    timestamp_ms = 1_800_000_000_000
    store.save_account_snapshot(
        "funding-reconcile", _funding_account_state(1000, timestamp_ms - 1000),
        expected_version=0,
    )
    store.commit_funding_settlement(
        "funding-reconcile", _funding_account_state(999.8, timestamp_ms, -0.2),
        expected_account_version=1, symbol="BTCUSDT",
        funding_timestamp_ms=timestamp_ms, funding_rate="0.001",
        mark_price="100", signed_position_quantity="2",
        expected_cursor_timestamp_ms=None,
    )

    result = store.mark_funding_ledger_reconciliation_required("funding-reconcile")

    assert result["status"] == "reconciliation_required"
    assert result["ledger_version"] == 1
    assert result["updated_cursors"] == 1
    assert store.get_funding_ledger_state("funding-reconcile")["status"] == "reconciliation_required"
    assert store.get_funding_cursor("funding-reconcile", "BTCUSDT")["status"] == "reconciliation_required"
    repeated = store.mark_funding_ledger_reconciliation_required("funding-reconcile")
    assert repeated["status"] == "reconciliation_required"
    assert repeated["ledger_version"] == 1


def test_reconciliation_required_funding_ledger_rejects_new_settlement(tmp_path):
    store = make_store(tmp_path)
    first_timestamp = 1_800_000_000_000
    store.save_account_snapshot(
        "funding-reconcile-stop",
        _funding_account_state(1000, first_timestamp - 1000),
        expected_version=0,
    )
    store.commit_funding_settlement(
        "funding-reconcile-stop",
        _funding_account_state(999.8, first_timestamp, -0.2),
        expected_account_version=1, symbol="BTCUSDT",
        funding_timestamp_ms=first_timestamp, funding_rate="0.001",
        mark_price="100", signed_position_quantity="2",
        expected_cursor_timestamp_ms=None,
    )
    store.mark_funding_ledger_reconciliation_required("funding-reconcile-stop")

    with pytest.raises(RuntimeError, match="对账"):
        store.commit_funding_settlement(
            "funding-reconcile-stop",
            _funding_account_state(999.6, first_timestamp + 8 * 60 * 60 * 1000, -0.4),
            expected_account_version=2, symbol="BTCUSDT",
            funding_timestamp_ms=first_timestamp + 8 * 60 * 60 * 1000,
            funding_rate="0.001", mark_price="100",
            signed_position_quantity="2",
            expected_cursor_timestamp_ms=first_timestamp,
        )

    assert store.get_funding_ledger_state("funding-reconcile-stop")["ledger_version"] == 1
    assert store.load_account_snapshot("funding-reconcile-stop")["version"] == 2

