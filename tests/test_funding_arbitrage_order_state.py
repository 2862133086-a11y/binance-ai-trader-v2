import pytest

from backend.trading.funding_arbitrage_order_state import (
    FundingArbitrageOrderStateMachine,
)
from backend.trading.funding_arbitrage_account_store import (
    FundingArbitrageAccountStore,
)


def make_machine(max_age=100, state_store=None, order_key=None):
    return FundingArbitrageOrderStateMachine(
        symbol="BTCUSDT",
        spot_order_id="paper-spot-1",
        perpetual_order_id="paper-perp-1",
        spot_side="BUY",
        perpetual_side="SELL",
        spot_quantity=0.001,
        perpetual_quantity=0.001,
        created_at_ms=1_000,
        max_order_age_ms=max_age,
        state_store=state_store,
        order_key=order_key,
    )


def update(machine, leg, status, filled, price, timestamp, reason=None):
    return machine.apply_update(
        leg,
        status=status,
        filled_quantity=filled,
        average_fill_price=price,
        timestamp_ms=timestamp,
        reason=reason,
    )


def test_both_legs_fully_filled_produce_hedged_state():
    machine = make_machine()
    assert update(machine, "spot", "SUBMITTED", 0, None, 1_001)["status"] == "accepted"
    assert update(machine, "perpetual", "SUBMITTED", 0, None, 1_002)["status"] == "accepted"
    update(machine, "spot", "FILLED", 0.001, 100_000, 1_003)
    result = update(machine, "perpetual", "FILLED", 0.001, 100_010, 1_004)

    assert result["aggregate_status"] == "HEDGED_FILLED"
    assert machine.get_state()["aggregate_status"] == "HEDGED_FILLED"


def test_one_filled_leg_is_reported_as_incomplete_hedge():
    machine = make_machine()
    update(machine, "spot", "SUBMITTED", 0, None, 1_001)
    update(machine, "perpetual", "SUBMITTED", 0, None, 1_002)
    result = update(machine, "spot", "FILLED", 0.001, 100_000, 1_003)

    assert result["aggregate_status"] == "HEDGE_INCOMPLETE"


def test_partial_fill_then_cancel_requires_emergency_unwind():
    machine = make_machine()
    update(machine, "spot", "SUBMITTED", 0, None, 1_001)
    update(machine, "perpetual", "SUBMITTED", 0, None, 1_002)
    update(machine, "spot", "PARTIALLY_FILLED", 0.0004, 100_000, 1_003)
    update(machine, "perpetual", "CANCEL_PENDING", 0, None, 1_004)
    result = update(
        machine, "perpetual", "CANCELLED", 0, None, 1_005, "counter-leg cancelled"
    )

    assert result["aggregate_status"] == "EMERGENCY_UNWIND_REQUIRED"


def test_both_legs_rejected_without_fills_close_cleanly():
    machine = make_machine()
    update(machine, "spot", "SUBMITTED", 0, None, 1_001)
    update(machine, "perpetual", "SUBMITTED", 0, None, 1_002)
    update(machine, "spot", "REJECTED", 0, None, 1_003, "paper rejection")
    result = update(machine, "perpetual", "REJECTED", 0, None, 1_004, "paper rejection")

    assert result["aggregate_status"] == "CLOSED_NO_FILL"


def test_partial_fill_event_cannot_decrease_or_exceed_order_quantity():
    machine = make_machine()
    update(machine, "spot", "SUBMITTED", 0, None, 1_001)
    accepted = update(machine, "spot", "PARTIALLY_FILLED", 0.0005, 100_000, 1_002)
    assert accepted["status"] == "accepted"

    lower = update(machine, "spot", "PARTIALLY_FILLED", 0.0004, 100_000, 1_003)
    greater = update(machine, "spot", "FILLED", 0.0011, 100_000, 1_004)
    assert lower["status"] == "rejected"
    assert greater["status"] == "rejected"


def test_order_events_must_be_monotonic_and_valid():
    machine = make_machine()
    update(machine, "spot", "SUBMITTED", 0, None, 1_001)
    duplicate = update(machine, "spot", "PARTIALLY_FILLED", 0.0005, 100_000, 1_001)
    invalid_leg = machine.apply_update(
        [], status="FILLED", filled_quantity=0.001,
        average_fill_price=100_000, timestamp_ms=1_002,
    )
    invalid_status = machine.apply_update(
        "spot", status=[], filled_quantity=0.001,
        average_fill_price=100_000, timestamp_ms=1_002,
    )

    assert duplicate["status"] == "rejected"
    assert invalid_leg["status"] == "rejected"
    assert invalid_status["status"] == "rejected"


def test_expired_order_pair_with_one_fill_requires_emergency_unwind():
    machine = make_machine(max_age=10)
    update(machine, "spot", "SUBMITTED", 0, None, 1_001)
    update(machine, "perpetual", "SUBMITTED", 0, None, 1_002)
    update(machine, "spot", "PARTIALLY_FILLED", 0.0005, 100_000, 1_003)

    result = machine.expire_overdue(timestamp_ms=1_011)
    assert result["status"] == "expired"
    assert result["expired_legs"] == ["spot", "perpetual"]
    assert result["aggregate_status"] == "EMERGENCY_UNWIND_REQUIRED"


def test_order_state_machine_rejects_same_direction_or_invalid_inputs():
    with pytest.raises(ValueError, match="方向必须相反"):
        FundingArbitrageOrderStateMachine(
            symbol="BTCUSDT",
            spot_order_id="s",
            perpetual_order_id="p",
            spot_side="BUY",
            perpetual_side="BUY",
            spot_quantity=1,
            perpetual_quantity=1,
            created_at_ms=1,
        )
    with pytest.raises(ValueError, match="数量"):
        FundingArbitrageOrderStateMachine(
            symbol="BTCUSDT",
            spot_order_id="s",
            perpetual_order_id="p",
            spot_side="BUY",
            perpetual_side="SELL",
            spot_quantity=True,
            perpetual_quantity=1,
            created_at_ms=1,
        )

def test_one_leg_rejected_without_fills_requires_cancelling_counter_leg():
    machine = make_machine()
    update(machine, "spot", "SUBMITTED", 0, None, 1_001)
    update(machine, "perpetual", "SUBMITTED", 0, None, 1_002)
    result = update(machine, "spot", "REJECTED", 0, None, 1_003, "rejected")

    assert result["aggregate_status"] == "CANCEL_OTHER_LEG_REQUIRED"

def test_order_cannot_be_marked_expired_before_timeout():
    machine = make_machine(max_age=100)
    update(machine, "spot", "SUBMITTED", 0, None, 1_001)
    result = update(machine, "spot", "EXPIRED", 0, None, 1_050)
    assert result["status"] == "rejected"
    assert "尚未超过" in result["reason"]

def test_order_state_machine_restores_partial_fills_and_event_history():
    store = FundingArbitrageAccountStore(":memory:")
    try:
        machine = make_machine(state_store=store, order_key="BTCUSDT-order-1")
        update(machine, "spot", "SUBMITTED", 0, None, 1_001)
        update(machine, "perpetual", "SUBMITTED", 0, None, 1_002)
        partial = update(machine, "spot", "PARTIALLY_FILLED", 0.0004, 100_000, 1_003)
        assert partial["status"] == "accepted"

        recovered = FundingArbitrageOrderStateMachine.restore_from_store(
            store, "BTCUSDT-order-1"
        )
        state = recovered.get_state()
        assert state["aggregate_status"] == "PARTIALLY_FILLED"
        assert state["legs"]["spot"]["filled_quantity"] == 0.0004
        assert state["event_count"] == 3
        assert state["persistence_enabled"] is True

        cancelled = update(recovered, "perpetual", "CANCEL_PENDING", 0, None, 1_004)
        assert cancelled["status"] == "accepted"
    finally:
        store.close()


def test_order_state_persistence_failure_rolls_back_update():
    class FailingStore:
        def __init__(self):
            self.calls = 0

        def load_order_state(self, order_key):
            return None

        def save_order_state(self, order_key, state, *, expected_version):
            self.calls += 1
            if self.calls == 1:
                return 1
            raise RuntimeError("storage unavailable")

    machine = make_machine(
        state_store=FailingStore(),
        order_key="BTCUSDT-order-fail",
    )
    result = update(machine, "spot", "SUBMITTED", 0, None, 1_001)

    assert result["status"] == "rejected"
    assert "持久化失败" in result["reason"]
    assert machine.get_state()["legs"]["spot"]["status"] == "NEW"
    assert machine.get_state()["event_count"] == 0


def test_order_state_optimistic_version_rejects_stale_machine_updates():
    store = FundingArbitrageAccountStore(":memory:")
    try:
        first = make_machine(state_store=store, order_key="BTCUSDT-order-cas")
        stale = make_machine(state_store=store, order_key="BTCUSDT-order-cas")

        assert update(first, "spot", "SUBMITTED", 0, None, 1_001)["status"] == "accepted"
        result = update(stale, "perpetual", "SUBMITTED", 0, None, 1_002)

        assert result["status"] == "rejected"
        assert "版本冲突" in result["reason"]
        assert stale.get_state()["legs"]["perpetual"]["status"] == "NEW"
        recovered = FundingArbitrageOrderStateMachine.restore_from_store(
            store, "BTCUSDT-order-cas"
        )
        assert recovered.get_state()["legs"]["spot"]["status"] == "SUBMITTED"
    finally:
        store.close()


def test_order_state_restore_rejects_different_order_configuration():
    store = FundingArbitrageAccountStore(":memory:")
    try:
        make_machine(state_store=store, order_key="BTCUSDT-order-config")
        with pytest.raises(ValueError, match="配置不匹配"):
            FundingArbitrageOrderStateMachine(
                symbol="BTCUSDT",
                spot_order_id="different-spot",
                perpetual_order_id="paper-perp-1",
                spot_side="BUY",
                perpetual_side="SELL",
                spot_quantity=0.001,
                perpetual_quantity=0.001,
                created_at_ms=1_000,
                max_order_age_ms=100,
                state_store=store,
                order_key="BTCUSDT-order-config",
            )
    finally:
        store.close()



def test_order_state_rejects_quantity_that_overflows_float_conversion():
    with pytest.raises(ValueError, match="数量"):
        FundingArbitrageOrderStateMachine(
            symbol="BTCUSDT",
            spot_order_id="huge-spot",
            perpetual_order_id="huge-perp",
            spot_side="BUY",
            perpetual_side="SELL",
            spot_quantity=10 ** 10000,
            perpetual_quantity=1,
            created_at_ms=1_000,
        )



def test_late_fill_after_cancel_ack_is_reconciled_only_if_exchange_time_precedes_ack():
    machine = make_machine()
    update(machine, "spot", "SUBMITTED", 0, None, 1_001)
    update(machine, "perpetual", "SUBMITTED", 0, None, 1_002)
    update(machine, "spot", "PARTIALLY_FILLED", 0.0004, 100_000, 1_003)
    update(machine, "spot", "CANCEL_PENDING", 0.0004, 100_000, 1_004)
    update(machine, "spot", "CANCELLED", 0.0004, 100_000, 1_005, "cancel ack")

    reconciled = machine.reconcile_late_fill(
        "spot",
        filled_quantity=0.0006,
        average_fill_price=100_010,
        exchange_timestamp_ms=1_004,
        received_at_ms=1_006,
    )
    assert reconciled["status"] == "accepted"
    assert reconciled["event_type"] == "late_fill_reconciliation"
    assert reconciled["order_status"] == "CANCELLED"
    assert machine.get_state()["legs"]["spot"]["filled_quantity"] == pytest.approx(0.0006)
    assert machine.get_state()["aggregate_status"] == "EMERGENCY_UNWIND_REQUIRED"


def test_late_fill_reconciliation_can_promote_cancelled_leg_to_filled():
    machine = make_machine()
    update(machine, "spot", "SUBMITTED", 0, None, 1_001)
    update(machine, "perpetual", "SUBMITTED", 0, None, 1_002)
    update(machine, "perpetual", "FILLED", 0.001, 100_010, 1_003)
    update(machine, "spot", "CANCEL_PENDING", 0, None, 1_004)
    update(machine, "spot", "CANCELLED", 0, None, 1_005, "cancel ack")

    reconciled = machine.reconcile_late_fill(
        "spot",
        filled_quantity=0.001,
        average_fill_price=100_000,
        exchange_timestamp_ms=1_004,
        received_at_ms=1_006,
    )
    assert reconciled["status"] == "accepted"
    assert reconciled["order_status"] == "FILLED"
    assert reconciled["aggregate_status"] == "HEDGED_FILLED"


def test_late_fill_reconciliation_rejects_post_ack_time_and_replayed_receipts():
    machine = make_machine()
    update(machine, "spot", "SUBMITTED", 0, None, 1_001)
    update(machine, "spot", "CANCEL_PENDING", 0, None, 1_002)
    update(machine, "spot", "CANCELLED", 0, None, 1_005, "cancel ack")

    after_ack = machine.reconcile_late_fill(
        "spot",
        filled_quantity=0.0002,
        average_fill_price=100_000,
        exchange_timestamp_ms=1_006,
        received_at_ms=1_007,
    )
    accepted = machine.reconcile_late_fill(
        "spot",
        filled_quantity=0.0002,
        average_fill_price=100_000,
        exchange_timestamp_ms=1_004,
        received_at_ms=1_008,
    )
    replay = machine.reconcile_late_fill(
        "spot",
        filled_quantity=0.0003,
        average_fill_price=100_000,
        exchange_timestamp_ms=1_004,
        received_at_ms=1_008,
    )
    assert after_ack["status"] == "rejected"
    assert accepted["status"] == "accepted"
    assert replay["status"] == "rejected"


def test_late_fill_reconciliation_survives_persisted_order_state_restore(tmp_path):
    store = FundingArbitrageAccountStore(str(tmp_path / "late-fill.sqlite"))
    machine = make_machine(state_store=store, order_key="late-fill-order")
    update(machine, "spot", "SUBMITTED", 0, None, 1_001)
    update(machine, "spot", "CANCEL_PENDING", 0, None, 1_002)
    update(machine, "spot", "CANCELLED", 0, None, 1_005, "cancel ack")
    machine.reconcile_late_fill(
        "spot",
        filled_quantity=0.0003,
        average_fill_price=100_000,
        exchange_timestamp_ms=1_004,
        received_at_ms=1_006,
    )

    restored = make_machine(state_store=store, order_key="late-fill-order")
    state = restored.get_state()
    assert state["legs"]["spot"]["filled_quantity"] == pytest.approx(0.0003)
    assert state["legs"]["spot"]["last_received_at_ms"] == 1_006
    assert state["events"][-1]["event_type"] == "late_fill_reconciliation"



def test_late_fill_reconciliation_reopens_completed_execution_and_preserves_result():
    machine = make_machine()
    update(machine, "spot", "SUBMITTED", 0, None, 1_001)
    update(machine, "spot", "CANCEL_PENDING", 0, None, 1_002)
    update(machine, "spot", "CANCELLED", 0, None, 1_003, "cancel ack")
    assert machine.claim_execution()["status"] == "claimed"
    assert machine.complete_execution({"status": "emergency_unwind"})["status"] == "completed"

    result = machine.reconcile_late_fill(
        "spot",
        filled_quantity=0.0002,
        average_fill_price=100_000,
        exchange_timestamp_ms=1_002,
        received_at_ms=1_004,
    )
    state = machine.get_state()
    assert result["status"] == "accepted"
    assert state["execution"]["status"] == "pending"
    assert result["superseded_execution"]["result"]["status"] == "emergency_unwind"
    assert state["events"][-1]["superseded_execution"]["status"] == "completed"


def test_late_fill_reconciliation_is_deferred_while_execution_is_processing():
    machine = make_machine()
    update(machine, "spot", "SUBMITTED", 0, None, 1_001)
    update(machine, "spot", "CANCEL_PENDING", 0, None, 1_002)
    update(machine, "spot", "CANCELLED", 0, None, 1_003, "cancel ack")
    assert machine.claim_execution()["status"] == "claimed"

    deferred = machine.reconcile_late_fill(
        "spot",
        filled_quantity=0.0002,
        average_fill_price=100_000,
        exchange_timestamp_ms=1_002,
        received_at_ms=1_004,
    )
    assert deferred["status"] == "deferred"
    assert machine.get_state()["legs"]["spot"]["filled_quantity"] == 0

    machine.complete_execution({"status": "emergency_unwind"})
    retried = machine.reconcile_late_fill(
        "spot",
        filled_quantity=0.0002,
        average_fill_price=100_000,
        exchange_timestamp_ms=1_002,
        received_at_ms=1_004,
    )
    assert retried["status"] == "accepted"
    assert machine.get_state()["execution"]["status"] == "pending"



def test_out_of_order_fill_during_cancel_pending_is_reconciled_without_clearing_cancel():
    machine = make_machine()
    update(machine, "spot", "SUBMITTED", 0, None, 1_001)
    update(machine, "perpetual", "SUBMITTED", 0, None, 1_002)
    update(machine, "spot", "CANCEL_PENDING", 0, None, 1_005)

    reconciled = machine.reconcile_late_fill(
        "spot",
        filled_quantity=0.0002,
        average_fill_price=100_000,
        exchange_timestamp_ms=1_004,
        received_at_ms=1_006,
    )
    assert reconciled["status"] == "accepted"
    assert reconciled["order_status"] == "CANCEL_PENDING"

    cancelled = update(
        machine, "spot", "CANCELLED", 0.0002, 100_000, 1_007, "cancel ack"
    )
    assert cancelled["status"] == "accepted"
    assert machine.get_state()["aggregate_status"] == "EMERGENCY_UNWIND_REQUIRED"
