import time

import pytest

from backend.market_data import funding_arbitrage_market_data as market
from backend.strategy.funding_rate_arbitrage import evaluate_funding_arbitrage
from backend.trading.funding_arbitrage_execution import FundingArbitrageExecutionCoordinator
from backend.trading.funding_arbitrage_paper_trader import FundingArbitragePaperTrader
from backend.trading.funding_arbitrage_order_state import FundingArbitrageOrderStateMachine
from backend.trading.funding_arbitrage_account_store import FundingArbitrageAccountStore


def make_candidate(notional=80):
    now = int(time.time() * 1000)
    return evaluate_funding_arbitrage(
        symbol="BTCUSDT",
        spot_price=100_000,
        perpetual_mark_price=100_000,
        predicted_funding_rate=0.001,
        funding_interval_hours=8,
        next_funding_time_ms=now + 60 * 60 * 1000,
        data_timestamp_ms=now,
        now_ms=now,
        holding_period_hours=8,
        notional_usdt=notional,
        fee_rate=0.00002,
        slippage_rate=0.00001,
        basis_risk_buffer_rate=0.00001,
        funding_haircut=0.5,
    )


def make_coordinator():
    trader = FundingArbitragePaperTrader(
        initial_balance=200,
        fee_rate=0.0002,
        slippage_rate=0.0001,
        max_notional_percent=0.5,
    )
    return FundingArbitrageExecutionCoordinator(trader), trader


def execute(coordinator, spot_fraction, perp_fraction):
    return coordinator.execute_open(
        make_candidate(),
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
        spot_fill_fraction=spot_fraction,
        perpetual_fill_fraction=perp_fraction,
    )



def depth_book(*, timestamp_ms=1_000, bid_quantity=1.0, ask_quantity=1.0):
    return {
        "timestamp_ms": timestamp_ms,
        "bids": [["99900", str(bid_quantity)]],
        "asks": [["100100", str(ask_quantity)]],
    }



def test_public_order_book_orchestrator_fetches_and_executes_paper_only(monkeypatch):
    pair = {
        "status": "success",
        "symbol": "BTCUSDT",
        "receive_skew_ms": 20,
        "spot": depth_book(timestamp_ms=1_000),
        "perpetual": depth_book(timestamp_ms=1_000),
    }
    monkeypatch.setattr(
        market, "get_funding_arbitrage_order_books", lambda *args, **kwargs: pair
    )
    monkeypatch.setattr(
        "backend.trading.funding_arbitrage_execution.time.time",
        lambda: 1.001,
    )
    coordinator, trader = make_coordinator()
    result = coordinator.execute_from_public_order_books(
        make_candidate(),
        limit=20,
    )

    assert result["status"] == "opened"
    assert result["execution_source"] == "binance_public_order_books_paper_only"
    assert result["market_data_receive_skew_ms"] == 20
    assert result["execution_timestamp_ms"] == 1_000
    assert trader.position is not None


def test_public_order_book_orchestrator_fails_closed_on_data_error(monkeypatch):
    monkeypatch.setattr(
        market,
        "get_funding_arbitrage_order_books",
        lambda *args, **kwargs: {"status": "error", "message": "offline"},
    )
    coordinator, trader = make_coordinator()
    result = coordinator.execute_from_public_order_books(make_candidate())

    assert result["status"] == "rejected"
    assert "同步且有效" in result["reason"]
    assert trader.position is None
    assert trader.balance == 200


def test_order_book_depth_simulation_opens_with_actual_vwaps():
    coordinator, trader = make_coordinator()
    result = coordinator.execute_from_order_books(
        make_candidate(),
        timestamp_ms=1_001,
        spot_order_book=depth_book(),
        perpetual_order_book=depth_book(),
    )

    assert result["status"] == "opened"
    assert result["execution_source"] == "latency_aware_order_book_stress_simulation_with_bounded_repair"
    assert result["spot_fill"]["side"] == "BUY"
    assert result["perpetual_fill"]["side"] == "SELL"
    assert trader.position["spot_entry_price"] == 100_100
    assert trader.position["perpetual_entry_price"] == 99_900
    assert result["residual_base_quantity"] == 0
    assert result["estimated_residual_unwind_cost_usdt"] == 0
    assert trader.position["spot_quantity"] == pytest.approx(
        trader.position["perpetual_quantity"]
    )


def test_order_book_depth_imbalance_triggers_emergency_unwind():
    coordinator, trader = make_coordinator()
    result = coordinator.execute_from_order_books(
        make_candidate(),
        timestamp_ms=1_001,
        spot_order_book=depth_book(ask_quantity=1.0),
        perpetual_order_book=depth_book(bid_quantity=0.0001),
    )

    assert result["status"] == "emergency_unwind"
    assert result["position_opened"] is False
    assert result["estimated_emergency_cost_usdt"] > 0
    assert trader.position is None


def test_residual_cost_and_emergency_close_failure_reports_open_position(monkeypatch):
    """尾差成本记账与紧急平仓都失败时，不得谎报已退出。"""
    coordinator, trader = make_coordinator()
    monkeypatch.setattr(
        trader,
        "record_execution_adjustment_cost",
        lambda *args, **kwargs: {
            "status": "rejected",
            "reason": "forced residual ledger failure",
        },
    )
    monkeypatch.setattr(
        trader,
        "close_position",
        lambda *args, **kwargs: {
            "status": "rejected",
            "reason": "forced emergency close failure",
        },
    )

    result = coordinator.execute_open(
        make_candidate(),
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
        spot_fill_fraction=1,
        perpetual_fill_fraction=1,
        spot_execution_price=100_000,
        perpetual_execution_price=100_000,
        spot_filled_quantity=0.0008,
        perpetual_filled_quantity=0.000796,
    )

    assert result["status"] == "emergency_unwind_failed"
    assert result["position_opened"] is True
    assert result["unwind_status"] == "rejected"
    assert result["account_state"]["has_open_position"] is True
    assert trader.position is not None


def test_order_book_invalid_leg_rejects_both_before_paper_execution():
    coordinator, trader = make_coordinator()
    invalid_perpetual = depth_book(timestamp_ms=1)
    result = coordinator.execute_from_order_books(
        make_candidate(),
        timestamp_ms=10_000,
        spot_order_book=depth_book(timestamp_ms=10_000),
        perpetual_order_book=invalid_perpetual,
    )

    assert result["status"] == "rejected"
    assert "双腿均不执行" in result["reason"]
    assert trader.position is None
    assert trader.balance == 200



def test_filled_legs_are_unwound_when_paper_account_rejects_borrow_side():
    coordinator, trader = make_coordinator()
    rejected_candidate = make_candidate()
    rejected_candidate["direction"] = "spot_short_perpetual_long"

    result = coordinator.execute_open(
        rejected_candidate,
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
        spot_fill_fraction=1,
        perpetual_fill_fraction=1,
    )

    assert result["status"] == "emergency_unwind"
    assert "借币" in result["reason"]
    assert result["position_opened"] is False
    assert result["ledger_result"]["status"] == "recorded"
    assert trader.position is None
    assert trader.balance < 200
    assert trader.get_state()["execution_event_count"] == 1

def test_balanced_partial_fills_open_scaled_paper_position():
    coordinator, trader = make_coordinator()
    result = execute(coordinator, 0.5, 0.5)

    assert result["status"] == "opened"
    assert result["fill_fraction"] == 0.5
    assert trader.position["spot_notional_usdt"] < 80
    assert trader.position["perpetual_notional_usdt"] < 80
    assert trader.get_state()["has_open_position"] is True


def test_single_leg_fill_triggers_emergency_unwind_without_position():
    coordinator, trader = make_coordinator()
    result = execute(coordinator, 1.0, 0.0)

    assert result["status"] == "emergency_unwind"
    assert result["position_opened"] is False
    assert result["estimated_emergency_cost_usdt"] > 0
    assert result["ledger_cost_booked_usdt"] == result["estimated_emergency_cost_usdt"]
    assert trader.balance == 200 - result["estimated_emergency_cost_usdt"]
    assert trader.get_state()["execution_event_count"] == 1
    assert trader.position is None


def test_leg_fill_mismatch_above_threshold_triggers_emergency_unwind():
    coordinator, trader = make_coordinator()
    result = execute(coordinator, 1.0, 0.8)

    assert result["status"] == "emergency_unwind"
    assert result["leg_mismatch_percent"] > 1
    assert trader.position is None


def test_no_fills_are_recorded_without_opening_position():
    coordinator, trader = make_coordinator()
    result = execute(coordinator, 0.0, 0.0)

    assert result["status"] == "no_fill"
    assert trader.position is None
    assert coordinator.get_state()["event_count"] == 1


def test_invalid_fill_fraction_fails_closed():
    coordinator, trader = make_coordinator()
    result = execute(coordinator, True, 1.0)

    assert result["status"] == "rejected"
    assert trader.position is None


def test_coordinator_rejects_second_open_while_position_is_active():
    coordinator, trader = make_coordinator()
    assert execute(coordinator, 1.0, 1.0)["status"] == "opened"
    second = execute(coordinator, 1.0, 1.0)

    assert second["status"] == "rejected"
    assert trader.get_state()["has_open_position"] is True

def test_small_leg_residual_is_not_left_unreported():
    coordinator, trader = make_coordinator()
    result = coordinator.execute_open(
        make_candidate(),
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
        spot_fill_fraction=1.0,
        perpetual_fill_fraction=0.995,
    )

    assert result["status"] == "opened"
    assert result["matched_notional_usdt"] == 79.6
    assert result["residual_unhedged_notional_usdt"] == 0.4
    assert result["estimated_residual_unwind_cost_usdt"] > 0
    entry_mismatch = abs(
        trader.position["spot_notional_usdt"]
        - trader.position["perpetual_notional_usdt"]
    ) / max(
        trader.position["spot_notional_usdt"],
        trader.position["perpetual_notional_usdt"],
    )
    assert entry_mismatch < 0.001


def test_single_leg_emergency_cost_includes_entry_and_exit():
    coordinator, trader = make_coordinator()
    result = execute(coordinator, 1.0, 0.0)

    expected = 80 * (2 * 0.0002 + 2 * 0.0001)
    assert result["estimated_emergency_cost_usdt"] == expected
    assert result["ledger_cost_booked_usdt"] == expected
    assert trader.balance == 200 - expected
    assert trader.get_state()["execution_event_count"] == 1

def test_invalid_execution_timestamp_does_not_charge_emergency_cost():
    coordinator, trader = make_coordinator()
    result = coordinator.execute_open(
        make_candidate(),
        timestamp_ms=True,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
        spot_fill_fraction=1.0,
        perpetual_fill_fraction=0.0,
    )
    assert result["status"] == "rejected"
    assert trader.balance == 200
    assert trader.get_state()["execution_event_count"] == 0



def test_unhedged_candidate_above_account_limit_is_rejected_without_debit():
    coordinator, trader = make_coordinator()
    result = coordinator.execute_open(
        make_candidate(notional=150),
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
        spot_fill_fraction=1.0,
        perpetual_fill_fraction=0.0,
    )
    assert result["status"] == "rejected"
    assert trader.balance == 200
    assert trader.get_state()["execution_event_count"] == 0

def make_order_state(now, *, spot_side="BUY", perpetual_side="SELL"):
    return FundingArbitrageOrderStateMachine(
        symbol="BTCUSDT",
        spot_order_id="spot-paper-1",
        perpetual_order_id="perp-paper-1",
        spot_side=spot_side,
        perpetual_side=perpetual_side,
        spot_quantity=0.0008,
        perpetual_quantity=0.0008,
        created_at_ms=now,
    )


def order_update(machine, leg, status, filled, price, timestamp):
    return machine.apply_update(
        leg,
        status=status,
        filled_quantity=filled,
        average_fill_price=price,
        timestamp_ms=timestamp,
    )



def test_first_filled_leg_waits_for_active_counterleg_instead_of_cancelling_it():
    coordinator, trader = make_coordinator()
    now = int(time.time() * 1000)
    machine = make_order_state(now)
    order_update(machine, "spot", "SUBMITTED", 0, None, now + 1)
    order_update(machine, "perpetual", "SUBMITTED", 0, None, now + 2)
    order_update(machine, "spot", "FILLED", 0.0008, 100_000, now + 3)

    result = coordinator.execute_from_order_state(
        make_candidate(),
        machine,
        timestamp_ms=now + 4,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )

    assert result["status"] == "awaiting_counterleg_completion"
    assert result["aggregate_order_status"] == "HEDGE_INCOMPLETE"
    assert trader.position is None
    assert trader.balance == 200


def test_order_state_fully_filled_execution_is_idempotent_across_replay():
    coordinator, trader = make_coordinator()
    machine = FundingArbitrageOrderStateMachine(
        symbol="BTCUSDT",
        spot_order_id="paper-spot-idempotent",
        perpetual_order_id="paper-perp-idempotent",
        spot_side="BUY",
        perpetual_side="SELL",
        spot_quantity=0.0008,
        perpetual_quantity=0.0008,
        created_at_ms=1_000,
    )
    order_update(machine, "spot", "SUBMITTED", 0, None, 1_001)
    order_update(machine, "perpetual", "SUBMITTED", 0, None, 1_002)
    order_update(machine, "spot", "FILLED", 0.0008, 100_100, 1_003)
    order_update(machine, "perpetual", "FILLED", 0.0008, 99_900, 1_004)

    first = coordinator.execute_from_order_state(
        make_candidate(),
        machine,
        timestamp_ms=1_005,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )
    balance_after_first = trader.balance
    second = coordinator.execute_from_order_state(
        make_candidate(),
        machine,
        timestamp_ms=1_006,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )

    assert first["status"] == "opened"
    assert second["status"] == "opened"
    assert second["idempotent_replay"] is True
    assert trader.balance == balance_after_first
    assert trader.position is not None
    assert machine.get_state()["execution"]["status"] == "completed"


def test_order_state_emergency_unwind_is_not_charged_twice_after_restore():
    store = FundingArbitrageAccountStore(":memory:")
    try:
        machine = FundingArbitrageOrderStateMachine(
            symbol="BTCUSDT",
            spot_order_id="paper-spot-unwind-idempotent",
            perpetual_order_id="paper-perp-unwind-idempotent",
            spot_side="BUY",
            perpetual_side="SELL",
            spot_quantity=0.0008,
            perpetual_quantity=0.0008,
            created_at_ms=1_000,
            state_store=store,
            order_key="BTCUSDT-unwind-idempotent",
        )
        order_update(machine, "spot", "SUBMITTED", 0, None, 1_001)
        order_update(machine, "perpetual", "SUBMITTED", 0, None, 1_002)
        order_update(machine, "spot", "PARTIALLY_FILLED", 0.0004, 100_000, 1_003)
        order_update(machine, "perpetual", "REJECTED", 0, None, 1_004)

        coordinator, trader = make_coordinator()
        first = coordinator.execute_from_order_state(
            make_candidate(),
            machine,
            timestamp_ms=1_005,
            spot_reference_price=100_000,
            perpetual_reference_price=100_000,
        )
        balance_after_first = trader.balance
        recovered = FundingArbitrageOrderStateMachine.restore_from_store(
            store, "BTCUSDT-unwind-idempotent"
        )
        second = coordinator.execute_from_order_state(
            make_candidate(),
            recovered,
            timestamp_ms=1_006,
            spot_reference_price=100_000,
            perpetual_reference_price=100_000,
        )

        assert first["status"] == "emergency_unwind"
        assert second["status"] == "emergency_unwind"
        assert second["idempotent_replay"] is True
        assert trader.balance == balance_after_first
        assert recovered.get_state()["execution"]["status"] == "completed"
    finally:
        store.close()


def test_order_state_machine_fully_filled_legs_open_paper_hedge():
    coordinator, trader = make_coordinator()
    now = int(time.time() * 1000)
    machine = make_order_state(now)
    order_update(machine, "spot", "SUBMITTED", 0, None, now + 1)
    order_update(machine, "perpetual", "SUBMITTED", 0, None, now + 2)
    order_update(machine, "spot", "FILLED", 0.0008, 100_010, now + 3)
    order_update(machine, "perpetual", "FILLED", 0.0008, 99_990, now + 4)

    result = coordinator.execute_from_order_state(
        make_candidate(),
        machine,
        timestamp_ms=now + 5,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )

    assert result["status"] == "opened"
    assert trader.position is not None


def test_order_state_machine_unhedged_partial_fill_books_emergency_cost():
    coordinator, trader = make_coordinator()
    now = int(time.time() * 1000)
    machine = make_order_state(now)
    order_update(machine, "spot", "SUBMITTED", 0, None, now + 1)
    order_update(machine, "perpetual", "SUBMITTED", 0, None, now + 2)
    order_update(machine, "spot", "PARTIALLY_FILLED", 0.0004, 100_010, now + 3)
    order_update(machine, "perpetual", "REJECTED", 0, None, now + 4)

    result = coordinator.execute_from_order_state(
        make_candidate(),
        machine,
        timestamp_ms=now + 5,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )

    assert result["status"] == "emergency_unwind"
    assert result["source"] == "order_state_machine"
    assert result["position_opened"] is False
    assert result["ledger_result"]["status"] == "recorded"
    assert trader.position is None
    assert trader.balance < 200


def test_order_state_machine_waits_for_counter_leg_cancellation():
    coordinator, trader = make_coordinator()
    now = int(time.time() * 1000)
    machine = make_order_state(now)
    order_update(machine, "spot", "SUBMITTED", 0, None, now + 1)
    order_update(machine, "perpetual", "SUBMITTED", 0, None, now + 2)
    order_update(machine, "spot", "REJECTED", 0, None, now + 3)

    result = coordinator.execute_from_order_state(
        make_candidate(),
        machine,
        timestamp_ms=now + 4,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )

    assert result["status"] == "cancel_other_leg_required"
    assert trader.position is None
    assert trader.balance == 200

def test_fully_filled_orders_rejected_by_account_cap_are_unwound_and_booked():
    coordinator, trader = make_coordinator()
    now = int(time.time() * 1000)
    machine = FundingArbitrageOrderStateMachine(
        symbol="BTCUSDT",
        spot_order_id="spot-over-cap",
        perpetual_order_id="perp-over-cap",
        spot_side="BUY",
        perpetual_side="SELL",
        spot_quantity=0.0015,
        perpetual_quantity=0.0015,
        created_at_ms=now,
    )
    order_update(machine, "spot", "SUBMITTED", 0, None, now + 1)
    order_update(machine, "perpetual", "SUBMITTED", 0, None, now + 2)
    order_update(machine, "spot", "FILLED", 0.0015, 100_010, now + 3)
    order_update(machine, "perpetual", "FILLED", 0.0015, 99_990, now + 4)

    result = coordinator.execute_from_order_state(
        make_candidate(notional=150),
        machine,
        timestamp_ms=now + 5,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )

    assert result["status"] == "emergency_unwind"
    assert result["position_opened"] is False
    assert result["ledger_result"]["status"] == "recorded"
    assert trader.position is None
    assert trader.balance < 200

def test_order_state_machine_overfill_is_emergency_unwound():
    coordinator, trader = make_coordinator()
    now = int(time.time() * 1000)
    machine = FundingArbitrageOrderStateMachine(
        symbol="BTCUSDT",
        spot_order_id="spot-overfill",
        perpetual_order_id="perp-overfill",
        spot_side="BUY",
        perpetual_side="SELL",
        spot_quantity=0.001,
        perpetual_quantity=0.001,
        created_at_ms=now,
    )
    order_update(machine, "spot", "SUBMITTED", 0, None, now + 1)
    order_update(machine, "perpetual", "SUBMITTED", 0, None, now + 2)
    order_update(machine, "spot", "FILLED", 0.001, 100_000, now + 3)
    order_update(machine, "perpetual", "FILLED", 0.001, 100_000, now + 4)

    result = coordinator.execute_from_order_state(
        make_candidate(),
        machine,
        timestamp_ms=now + 5,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )

    assert result["status"] == "emergency_unwind"
    assert result["reason"] == "order_state_fill_exceeds_candidate_size"
    assert trader.position is None
    assert trader.balance < 200


def test_order_state_execution_uses_exact_average_fills_without_extra_slippage():
    now = int(time.time() * 1000)
    machine = FundingArbitrageOrderStateMachine(
        symbol="BTCUSDT",
        spot_order_id="spot-realistic-fill",
        perpetual_order_id="perp-realistic-fill",
        spot_side="BUY",
        perpetual_side="SELL",
        spot_quantity=0.0008,
        perpetual_quantity=0.0008,
        created_at_ms=now,
    )
    order_update(machine, "spot", "SUBMITTED", 0, None, now + 1)
    order_update(machine, "perpetual", "SUBMITTED", 0, None, now + 2)
    order_update(machine, "spot", "FILLED", 0.0008, 100_100, now + 3)
    order_update(machine, "perpetual", "FILLED", 0.0008, 99_900, now + 4)

    coordinator, trader = make_coordinator()
    result = coordinator.execute_from_order_state(
        make_candidate(),
        machine,
        timestamp_ms=max(int(time.time() * 1000), now + 5),
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )

    assert result["status"] == "opened"
    assert trader.position["spot_entry_price"] == 100_100
    assert trader.position["perpetual_entry_price"] == 99_900


def test_recovered_persisted_order_state_can_open_paper_position():
    store = FundingArbitrageAccountStore(":memory:")
    try:
        now = int(time.time() * 1000)
        machine = FundingArbitrageOrderStateMachine(
            symbol="BTCUSDT",
            spot_order_id="spot-restored",
            perpetual_order_id="perp-restored",
            spot_side="BUY",
            perpetual_side="SELL",
            spot_quantity=0.0008,
            perpetual_quantity=0.0008,
            created_at_ms=now,
            state_store=store,
            order_key="BTCUSDT-restored-order",
        )
        order_update(machine, "spot", "SUBMITTED", 0, None, now + 1)
        order_update(machine, "perpetual", "SUBMITTED", 0, None, now + 2)
        order_update(machine, "spot", "FILLED", 0.0008, 100_000, now + 3)
        order_update(machine, "perpetual", "FILLED", 0.0008, 100_000, now + 4)

        recovered = FundingArbitrageOrderStateMachine.restore_from_store(
            store, "BTCUSDT-restored-order"
        )
        coordinator, trader = make_coordinator()
        candidate_result = make_candidate()
        execution_time = max(int(time.time() * 1000), now + 5)
        result = coordinator.execute_from_order_state(
            candidate_result,
            recovered,
            timestamp_ms=execution_time,
            spot_reference_price=100_000,
            perpetual_reference_price=100_000,
        )

        assert result["status"] == "opened"
        assert trader.position is not None
        assert trader.get_state()["has_open_position"] is True
    finally:
        store.close()



def test_execution_coordinator_rejects_overflowing_reference_price_without_exception():
    coordinator, trader = make_coordinator()
    result = coordinator.execute_open(
        make_candidate(),
        timestamp_ms=1_000,
        spot_reference_price=10 ** 10000,
        perpetual_reference_price=100_000,
        spot_fill_fraction=1.0,
        perpetual_fill_fraction=1.0,
    )
    assert result["status"] == "rejected"
    assert trader.position is None
    assert trader.balance == 200



def test_order_state_commit_failure_requires_manual_reconciliation_without_replay(monkeypatch):
    store = FundingArbitrageAccountStore(":memory:")
    try:
        trader = FundingArbitragePaperTrader(
            initial_balance=200,
            fee_rate=0.0002,
            slippage_rate=0.0001,
            max_notional_percent=0.5,
            state_store=store,
            account_key="recovery-account",
        )
        coordinator = FundingArbitrageExecutionCoordinator(trader)
        machine = FundingArbitrageOrderStateMachine(
            symbol="BTCUSDT",
            spot_order_id="spot-recovery-window",
            perpetual_order_id="perp-recovery-window",
            spot_side="BUY",
            perpetual_side="SELL",
            spot_quantity=0.0008,
            perpetual_quantity=0.0008,
            created_at_ms=1_000,
            state_store=store,
            order_key="BTCUSDT-recovery-window",
        )
        order_update(machine, "spot", "SUBMITTED", 0, None, 1_001)
        order_update(machine, "perpetual", "SUBMITTED", 0, None, 1_002)
        order_update(machine, "spot", "FILLED", 0.0008, 100_100, 1_003)
        order_update(machine, "perpetual", "FILLED", 0.0008, 99_900, 1_004)

        monkeypatch.setattr(
            store,
            "save_account_and_order_state",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                RuntimeError("simulated atomic commit failure")
            ),
        )
        first = coordinator.execute_from_order_state(
            make_candidate(),
            machine,
            timestamp_ms=1_005,
            spot_reference_price=100_000,
            perpetual_reference_price=100_000,
        )
        balance_after_account_commit = trader.balance
        second = coordinator.execute_from_order_state(
            make_candidate(),
            machine,
            timestamp_ms=1_006,
            spot_reference_price=100_000,
            perpetual_reference_price=100_000,
        )

        assert first["status"] == "recovery_required"
        assert first["underlying_result"]["status"] == "opened"
        assert second["status"] == "recovery_required"
        assert second["execution_state"] == "in_progress"
        assert second["automatic_replay_allowed"] is False
        assert trader.balance == balance_after_account_commit
        assert trader.position is None
        assert trader.balance == 200
        assert machine.get_state()["execution"]["status"] == "processing"
        assert store.load_snapshot("recovery-account")["state"]["account"]["position"] is None
    finally:
        store.close()


def test_order_state_settlement_atomically_persists_account_and_completed_result():
    store = FundingArbitrageAccountStore(":memory:")
    try:
        trader = FundingArbitragePaperTrader(
            initial_balance=200,
            fee_rate=0.0002,
            slippage_rate=0.0001,
            max_notional_percent=0.5,
            state_store=store,
            account_key="atomic-account",
        )
        coordinator = FundingArbitrageExecutionCoordinator(trader)
        machine = FundingArbitrageOrderStateMachine(
            symbol="BTCUSDT",
            spot_order_id="spot-atomic",
            perpetual_order_id="perp-atomic",
            spot_side="BUY",
            perpetual_side="SELL",
            spot_quantity=0.0008,
            perpetual_quantity=0.0008,
            created_at_ms=1_000,
            state_store=store,
            order_key="BTCUSDT-atomic",
        )
        order_update(machine, "spot", "SUBMITTED", 0, None, 1_001)
        order_update(machine, "perpetual", "SUBMITTED", 0, None, 1_002)
        order_update(machine, "spot", "FILLED", 0.0008, 100_100, 1_003)
        order_update(machine, "perpetual", "FILLED", 0.0008, 99_900, 1_004)

        result = coordinator.execute_from_order_state(
            make_candidate(),
            machine,
            timestamp_ms=1_005,
            spot_reference_price=100_000,
            perpetual_reference_price=100_000,
        )
        account_snapshot = store.load_snapshot("atomic-account")
        order_snapshot = store.load_order_state("BTCUSDT-atomic")

        assert result["status"] == "opened"
        assert account_snapshot["version"] == 2
        assert account_snapshot["state"]["account"]["position"] is not None
        assert order_snapshot["state"]["execution"]["status"] == "completed"
        assert order_snapshot["state"]["execution"]["result"]["status"] == "opened"
        assert machine.get_state()["execution"]["status"] == "completed"

        replay = coordinator.execute_from_order_state(
            make_candidate(),
            machine,
            timestamp_ms=1_006,
            spot_reference_price=100_000,
            perpetual_reference_price=100_000,
        )
        assert replay["idempotent_replay"] is True
        assert store.load_snapshot("atomic-account")["version"] == 2

        restored_trader = FundingArbitragePaperTrader(
            initial_balance=200,
            fee_rate=0.0002,
            slippage_rate=0.0001,
            max_notional_percent=0.5,
            state_store=store,
            account_key="atomic-account",
        )
        restored_machine = FundingArbitrageOrderStateMachine.restore_from_store(
            store, "BTCUSDT-atomic"
        )
        restored_result = FundingArbitrageExecutionCoordinator(
            restored_trader
        ).execute_from_order_state(
            make_candidate(),
            restored_machine,
            timestamp_ms=1_007,
            spot_reference_price=100_000,
            perpetual_reference_price=100_000,
        )
        assert restored_result["idempotent_replay"] is True
        assert restored_trader.position is not None
        assert store.load_snapshot("atomic-account")["version"] == 2
    finally:
        store.close()


def test_competing_recovered_workers_only_one_can_claim_terminal_execution():
    store = FundingArbitrageAccountStore(":memory:")
    try:
        now = int(time.time() * 1000)
        machine = FundingArbitrageOrderStateMachine(
            symbol="BTCUSDT",
            spot_order_id="spot-competing-workers",
            perpetual_order_id="perp-competing-workers",
            spot_side="BUY",
            perpetual_side="SELL",
            spot_quantity=0.0008,
            perpetual_quantity=0.0008,
            created_at_ms=now,
            state_store=store,
            order_key="BTCUSDT-competing-workers",
        )
        order_update(machine, "spot", "SUBMITTED", 0, None, now + 1)
        order_update(machine, "perpetual", "SUBMITTED", 0, None, now + 2)
        order_update(machine, "spot", "FILLED", 0.0008, 100_000, now + 3)
        order_update(machine, "perpetual", "FILLED", 0.0008, 100_000, now + 4)

        worker_a = FundingArbitrageOrderStateMachine.restore_from_store(
            store, "BTCUSDT-competing-workers"
        )
        worker_b = FundingArbitrageOrderStateMachine.restore_from_store(
            store, "BTCUSDT-competing-workers"
        )

        first_claim = worker_a.claim_execution()
        second_claim = worker_b.claim_execution()

        assert first_claim == {"status": "claimed"}
        assert second_claim["status"] == "rejected"
        assert "版本冲突" in second_claim["reason"]

        recovered = FundingArbitrageOrderStateMachine.restore_from_store(
            store, "BTCUSDT-competing-workers"
        )
        recovery = recovered.get_execution_recovery_status()
        assert recovery["execution_status"] == "processing"
        assert recovery["aggregate_order_status"] == "HEDGED_FILLED"
        assert recovery["has_fills"] is True
        assert recovery["recovery_action"] == "manual_reconciliation_required"
        assert recovery["automatic_replay_allowed"] is False
    finally:
        store.close()


def test_execution_recovery_inspection_distinguishes_pending_and_completed():
    store = FundingArbitrageAccountStore(":memory:")
    try:
        now = int(time.time() * 1000)
        machine = FundingArbitrageOrderStateMachine(
            symbol="BTCUSDT",
            spot_order_id="spot-recovery-inspection",
            perpetual_order_id="perp-recovery-inspection",
            spot_side="BUY",
            perpetual_side="SELL",
            spot_quantity=0.0008,
            perpetual_quantity=0.0008,
            created_at_ms=now,
            state_store=store,
            order_key="BTCUSDT-recovery-inspection",
        )
        pending = machine.get_execution_recovery_status()
        assert pending["execution_status"] == "pending"
        assert pending["recovery_action"] == "safe_to_claim_if_terminal"
        assert pending["automatic_replay_allowed"] is True
        assert pending["durable"] is True

        assert machine.claim_execution()["status"] == "claimed"
        processing = machine.get_execution_recovery_status()
        assert processing["recovery_action"] == "manual_reconciliation_required"
        assert processing["automatic_replay_allowed"] is False

        assert machine.complete_execution({"status": "no_fill"})["status"] == "completed"
        completed = machine.get_execution_recovery_status()
        assert completed["execution_status"] == "completed"
        assert completed["recovery_action"] == "replay_cached_result"
        assert completed["automatic_replay_allowed"] is True
    finally:
        store.close()



def test_order_book_execution_passes_latency_and_depth_stress_assumptions():
    coordinator, _ = make_coordinator()
    now = int(time.time() * 1000)
    candidate = make_candidate(notional=20)
    candidate["spot_notional_usdt"] = 20
    candidate["perpetual_notional_usdt"] = 20
    result = coordinator.execute_from_order_books(
        candidate,
        timestamp_ms=now,
        spot_order_book=depth_book(timestamp_ms=now, ask_quantity=1.0, bid_quantity=1.0),
        perpetual_order_book=depth_book(timestamp_ms=now, ask_quantity=1.0, bid_quantity=1.0),
        max_slippage_bps=50,
        arrival_latency_ms=100,
        latency_slippage_bps_per_100ms=1.0,
        pre_arrival_depth_consumption_fraction=0.1,
    )
    assert result["spot_fill"]["arrival_latency_ms"] == 100
    assert result["perpetual_fill"]["pre_arrival_depth_consumption_fraction"] == 0.1
    assert result["execution_source"] == "latency_aware_order_book_stress_simulation_with_bounded_repair"



def test_order_book_single_leg_repair_uses_fresh_snapshot_before_unwind():
    coordinator, trader = make_coordinator()
    initial_spot = depth_book(timestamp_ms=1_000, ask_quantity=0.0001)
    initial_perpetual = depth_book(timestamp_ms=1_000, bid_quantity=0.001)
    repair_spot = depth_book(timestamp_ms=1_002, ask_quantity=0.001)
    repair_perpetual = depth_book(timestamp_ms=1_002, bid_quantity=0.001)

    result = coordinator.execute_from_order_books(
        make_candidate(),
        timestamp_ms=1_001,
        spot_order_book=initial_spot,
        perpetual_order_book=initial_perpetual,
        repair_order_books=[{
            "timestamp_ms": 1_002,
            "spot": repair_spot,
            "perpetual": repair_perpetual,
        }],
        max_repair_attempts=1,
    )

    assert result["status"] == "opened"
    assert result["repair_attempt_count"] == 1
    assert result["repair_attempts"][0]["leg"] == "spot"
    assert result["repair_attempts"][0]["status"] in {"filled", "partial"}
    assert trader.position["spot_quantity"] == pytest.approx(
        trader.position["perpetual_quantity"]
    )


def test_order_book_single_leg_repair_is_bounded_and_unwinds_if_still_imbalanced():
    coordinator, trader = make_coordinator()
    result = coordinator.execute_from_order_books(
        make_candidate(),
        timestamp_ms=1_001,
        spot_order_book=depth_book(ask_quantity=0.0001),
        perpetual_order_book=depth_book(bid_quantity=0.001),
        repair_order_books=[{
            "timestamp_ms": 1_002,
            "spot": depth_book(timestamp_ms=1_002, ask_quantity=0.0001),
            "perpetual": depth_book(timestamp_ms=1_002),
        }],
        max_repair_attempts=1,
    )
    assert result["status"] == "emergency_unwind"
    assert result["repair_attempt_count"] == 1
    assert result["repair_exhausted"] is True
    assert trader.position is None


def test_order_book_repair_rejects_unbounded_retry_configuration():
    coordinator, trader = make_coordinator()
    result = coordinator.execute_from_order_books(
        make_candidate(),
        timestamp_ms=1_001,
        spot_order_book=depth_book(),
        perpetual_order_book=depth_book(),
        repair_order_books=[],
        max_repair_attempts=4,
    )
    assert result["status"] == "rejected"
    assert "0到3次" in result["reason"]
    assert trader.position is None



def test_order_book_single_leg_repair_rejects_out_of_order_snapshot_timestamps():
    coordinator, trader = make_coordinator()
    result = coordinator.execute_from_order_books(
        make_candidate(),
        timestamp_ms=1_001,
        spot_order_book=depth_book(),
        perpetual_order_book=depth_book(),
        repair_order_books=[
            {
                "timestamp_ms": 1_003,
                "spot": depth_book(timestamp_ms=1_003),
                "perpetual": depth_book(timestamp_ms=1_003),
            },
            {
                "timestamp_ms": 1_002,
                "spot": depth_book(timestamp_ms=1_002),
                "perpetual": depth_book(timestamp_ms=1_002),
            },
        ],
        max_repair_attempts=2,
    )
    assert result["status"] == "rejected"
    assert "有序" in result["reason"]
    assert trader.position is None



def test_order_book_single_leg_repair_requires_strictly_newer_snapshots():
    coordinator, trader = make_coordinator()
    result = coordinator.execute_from_order_books(
        make_candidate(),
        timestamp_ms=1_001,
        spot_order_book=depth_book(),
        perpetual_order_book=depth_book(),
        repair_order_books=[{
            "timestamp_ms": 1_001,
            "spot": depth_book(timestamp_ms=1_001),
            "perpetual": depth_book(timestamp_ms=1_001),
        }],
        max_repair_attempts=1,
    )
    assert result["status"] == "rejected"
    assert "有序" in result["reason"]
    assert trader.position is None



class _RecoveryGateAdapter:
    def __init__(self, pairs=None, *, readiness=None, fail=False):
        self.pairs = pairs or []
        self.readiness = readiness or {
            "status": "ready",
            "new_entries_allowed": True,
        }
        self.fail = fail

    def get_execution_readiness(self):
        if self.fail:
            raise OSError("ledger unavailable")
        return self.readiness

    def list_open_pairs(self, *, limit=100):
        if self.fail:
            raise OSError("ledger unavailable")
        assert limit == 100
        return self.pairs


def test_unified_ledger_recovery_gate_blocks_new_entry_when_pair_is_unfinished():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    adapter = _RecoveryGateAdapter(pairs=[{
        "pair_id": "pair-after-restart",
        "symbol": "BTCUSDT",
        "status": "opening",
    }])
    coordinator = FundingArbitrageExecutionCoordinator(
        trader, unified_ledger_adapter=adapter
    )

    result = execute(coordinator, 1.0, 1.0)

    assert result["status"] == "reconciliation_required"
    assert result["unfinished_pair_count"] == 1
    assert result["new_entries_allowed"] is False
    assert result["automatic_retry_allowed"] is False
    assert trader.position is None
    assert trader.balance == 200


def test_unified_ledger_recovery_gate_fails_closed_on_audit_or_store_error():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    adapter = _RecoveryGateAdapter(fail=True)
    coordinator = FundingArbitrageExecutionCoordinator(
        trader, unified_ledger_adapter=adapter
    )

    result = execute(coordinator, 1.0, 1.0)

    assert result["status"] == "reconciliation_required"
    assert result["new_entries_allowed"] is False
    assert result["automatic_retry_allowed"] is False
    assert trader.position is None
    assert trader.balance == 200


def test_unified_ledger_recovery_gate_blocks_when_integrity_audit_is_unhealthy():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    adapter = _RecoveryGateAdapter(readiness={
        "status": "reconciliation_required",
        "new_entries_allowed": False,
        "issues": [{"code": "cash_mismatch"}],
    })
    coordinator = FundingArbitrageExecutionCoordinator(
        trader, unified_ledger_adapter=adapter
    )

    result = execute(coordinator, 1.0, 1.0)

    assert result["status"] == "reconciliation_required"
    assert trader.position is None
    assert trader.balance == 200


def test_healthy_unified_ledger_recovery_gate_does_not_fall_back_to_standalone_balance():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    adapter = _RecoveryGateAdapter()
    coordinator = FundingArbitrageExecutionCoordinator(
        trader, unified_ledger_adapter=adapter
    )

    result = execute(coordinator, 1.0, 1.0)

    assert result["status"] == "unified_ledger_execution_not_integrated"
    assert result["new_entries_allowed"] is False
    assert result["automatic_retry_allowed"] is False
    assert trader.position is None
    assert trader.balance == 200
