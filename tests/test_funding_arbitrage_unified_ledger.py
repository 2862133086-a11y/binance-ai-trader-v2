import sqlite3
from decimal import Decimal

import pytest

from backend.trading.funding_arbitrage_unified_ledger import (
    FundingArbitrageUnifiedLedger,
)
from backend.trading.unified_portfolio_ledger import UnifiedPaperPortfolioLedger


def make_bridge(tmp_path, *, currency="USDT"):
    ledger = UnifiedPaperPortfolioLedger(tmp_path / "unified.sqlite3")
    return FundingArbitrageUnifiedLedger(ledger, currency=currency)


def test_arbitrage_reservation_shares_the_single_200_usdt_account(tmp_path):
    bridge = make_bridge(tmp_path)
    reserved = bridge.reserve_entry(
        event_id="arb-reserve-1", reservation_id="arb-order-1", amount="80",
    )
    assert reserved["status"] == "reserved"
    state = bridge.snapshot()
    assert state["cash"]["USDT"]["balance"] == "200"
    assert state["cash"]["USDT"]["reserved"] == "80"
    assert state["cash"]["USDT"]["available"] == "120"
    assert len(state["cash"]) == 1


def test_arbitrage_fill_funding_fee_and_borrow_cost_are_idempotent(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.reserve_entry(
        event_id="arb-reserve", reservation_id="arb-order", amount="100",
    )
    assert bridge.consume_fill(
        event_id="arb-fill-event", reservation_id="arb-order",
        fill_id="spot-leg-fill-1", amount="40",
    )["status"] == "consumed"
    assert bridge.consume_fill(
        event_id="arb-fill-event", reservation_id="arb-order",
        fill_id="spot-leg-fill-1", amount="40",
    )["status"] == "duplicate"
    assert bridge.record_funding(
        event_id="funding-event-1", funding_event_id="BTCUSDT:1700",
        amount="2.5",
    )["status"] == "applied"
    assert bridge.record_funding(
        event_id="funding-event-1", funding_event_id="BTCUSDT:1700",
        amount="2.5",
    )["status"] == "duplicate"
    bridge.record_fee(event_id="fee-1", execution_id="spot-open-1", amount="0.4")
    bridge.record_borrow_cost(
        event_id="borrow-1", borrow_interval_id="borrow:BTC:1h", amount="0.1",
    )
    cash = bridge.snapshot()["cash"]["USDT"]
    assert Decimal(cash["balance"]) == Decimal("162")
    assert cash["reserved"] == "60"


def test_arbitrage_negative_funding_and_realized_loss_are_debits(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.record_funding(
        event_id="funding-paid", funding_event_id="ETHUSDT:funding:1",
        amount="-1.25",
    )
    bridge.record_realized_pnl(
        event_id="close-loss", close_id="arb-close-1", amount="-3.75",
    )
    assert float(bridge.snapshot()["cash"]["USDT"]["balance"]) == 195.0


def test_arbitrage_cost_rejects_negative_input_and_release_returns_unused_cash(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.reserve_entry(
        event_id="reserve", reservation_id="order", amount="50",
    )
    with pytest.raises(ValueError, match="nonnegative"):
        bridge.record_fee(event_id="bad-fee", execution_id="fee", amount="-1")
    bridge.release_unfilled(
        event_id="release", reservation_id="order", amount="50",
    )
    assert bridge.snapshot()["cash"]["USDT"]["available"] == "200"


def test_arbitrage_adapter_rejects_non_unified_ledger(tmp_path):
    with pytest.raises(ValueError, match="UnifiedPaperPortfolioLedger"):
        FundingArbitrageUnifiedLedger(object())

def test_bridge_persists_paired_leg_state_in_the_shared_ledger(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.reserve_entry(
        event_id="reserve-pair", reservation_id="pair-order", amount="100",
    )
    assert bridge.create_pair(
        event_id="create-pair", pair_id="pair-1",
        reservation_id="pair-order", symbol="BTCUSDT",
    )["status"] == "opening"
    assert bridge.record_leg_fill(
        event_id="spot-fill", pair_id="pair-1", leg="spot",
        fill_id="spot-fill-1", notional="50", cash_consumption="40",
    )["status"] == "opening"
    assert bridge.record_leg_fill(
        event_id="perp-fill", pair_id="pair-1", leg="perpetual",
        fill_id="perp-fill-1", notional="50.1", cash_consumption="20",
    )["status"] == "balanced"
    state = bridge.snapshot()
    assert state["cash"]["USDT"]["balance"] == "140"
    assert state["cash"]["USDT"]["reserved"] == "40"


def test_unfilled_pair_cancel_releases_shared_cash_and_is_idempotent(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.reserve_entry(event_id="cancel-reserve", reservation_id="cancel-order", amount="100")
    bridge.create_pair(event_id="cancel-create", pair_id="cancel-pair",
                       reservation_id="cancel-order", symbol="BTCUSDT")
    cancelled = bridge.cancel_pair(event_id="cancel-event", pair_id="cancel-pair",
                                   reason="perpetual_leg_rejected")
    assert cancelled["status"] == "cancelled"
    assert cancelled["released_amount"] == "100"
    snapshot = bridge.snapshot()
    assert snapshot["cash"]["USDT"]["balance"] == "200"
    assert snapshot["cash"]["USDT"]["reserved"] == "0"
    assert snapshot["cash"]["USDT"]["available"] == "200"
    assert snapshot["reservations"][0]["status"] == "released"

    replay = bridge.cancel_pair(event_id="cancel-event", pair_id="cancel-pair",
                                reason="perpetual_leg_rejected")
    assert replay["status"] == "duplicate"
    assert bridge.snapshot() == snapshot


def test_pair_cancel_rejects_balanced_pair_and_preserves_reservation(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.reserve_entry(event_id="balanced-reserve", reservation_id="balanced-order", amount="100")
    bridge.create_pair(event_id="balanced-create", pair_id="balanced-pair",
                       reservation_id="balanced-order", symbol="BTCUSDT")
    bridge.record_leg_fill(event_id="balanced-spot", pair_id="balanced-pair",
                           leg="spot", fill_id="balanced-spot-fill",
                           notional="50", cash_consumption="40")
    bridge.record_leg_fill(event_id="balanced-perp", pair_id="balanced-pair",
                           leg="perpetual", fill_id="balanced-perp-fill",
                           notional="50", cash_consumption="40")
    with pytest.raises(ValueError, match="filled legs require an explicit emergency unwind"):
        bridge.cancel_pair(event_id="invalid-balanced-cancel", pair_id="balanced-pair",
                           reason="should_not_cancel_balanced_pair")
    assert bridge.snapshot()["cash"]["USDT"]["reserved"] == "20"


def test_pair_with_executed_single_leg_cannot_be_cancelled_without_unwind(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.reserve_entry(event_id="risk-reserve", reservation_id="risk-order", amount="100")
    bridge.create_pair(event_id="risk-create", pair_id="risk-pair", reservation_id="risk-order", symbol="BTCUSDT")
    bridge.record_leg_fill(event_id="risk-spot", pair_id="risk-pair", leg="spot", fill_id="risk-spot-fill", notional="50", cash_consumption="40")
    before = bridge.snapshot()
    with pytest.raises(ValueError, match="executed exposure"):
        bridge.cancel_pair(event_id="unsafe-cancel", pair_id="risk-pair", reason="perpetual_leg_rejected")
    assert bridge.snapshot() == before
    assert bridge.snapshot()["cash"]["USDT"]["reserved"] == "60"


def test_pair_state_can_be_recovered_after_reopening_unified_ledger(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.reserve_entry(event_id="restore-reserve", reservation_id="restore-order", amount="100")
    bridge.create_pair(event_id="restore-create", pair_id="restore-pair",
                       reservation_id="restore-order", symbol="BTCUSDT")
    bridge.record_leg_fill(event_id="restore-spot", pair_id="restore-pair",
                           leg="spot", fill_id="restore-spot-fill",
                           notional="50", cash_consumption="40")

    restarted_ledger = UnifiedPaperPortfolioLedger(tmp_path / "unified.sqlite3")
    restarted = FundingArbitrageUnifiedLedger(restarted_ledger)
    state = restarted.get_pair_state(pair_id="restore-pair")
    assert state["status"] == "opening"
    assert state["spot_filled"] == "50"
    assert state["perpetual_filled"] == "0"
    assert state["reservation"]["remaining"] == "60"
    assert state["reservation"]["status"] == "open"
    assert [fill["fill_id"] for fill in state["fills"]] == ["restore-spot-fill"]



def test_arbitrage_cash_flows_keep_order_and_position_traceability(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.record_fee(
        event_id="trace-fee", execution_id="spot-close-fee", amount="0.2",
        order_id="paper-order-close-9", position_id="paper-position-arb-3",
    )
    bridge.record_funding(
        event_id="trace-funding", funding_event_id="BTCUSDT:funding:trace",
        amount="0.75", position_id="paper-position-arb-3",
    )
    bridge.record_borrow_cost(
        event_id="trace-borrow", borrow_interval_id="borrow:BTC:trace",
        amount="0.05", position_id="paper-position-arb-3",
    )
    bridge.record_realized_pnl(
        event_id="trace-pnl", close_id="arb-close-trace", amount="1.1",
        order_id="paper-order-close-9", position_id="paper-position-arb-3",
    )

    fee = bridge.ledger.get_event("trace-fee")
    funding = bridge.ledger.get_event("trace-funding")
    borrow = bridge.ledger.get_event("trace-borrow")
    pnl = bridge.ledger.get_event("trace-pnl")
    assert fee["payload"]["order_id"] == "paper-order-close-9"
    assert fee["payload"]["position_id"] == "paper-position-arb-3"
    assert funding["payload"]["position_id"] == "paper-position-arb-3"
    assert borrow["payload"]["position_id"] == "paper-position-arb-3"
    assert pnl["payload"]["order_id"] == "paper-order-close-9"
    assert pnl["payload"]["position_id"] == "paper-position-arb-3"


def test_arbitrage_cash_flow_traceability_is_optional_for_legacy_callers(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.record_fee(event_id="legacy-trace-fee", execution_id="legacy-exec", amount="0.1")
    payload = bridge.ledger.get_event("legacy-trace-fee")["payload"]
    assert "order_id" not in payload
    assert "position_id" not in payload



def test_arbitrage_reservation_requires_healthy_unified_ledger(tmp_path, monkeypatch):
    bridge = make_bridge(tmp_path)
    readiness = bridge.get_execution_readiness()
    assert readiness["status"] == "ready"
    assert readiness["new_entries_allowed"] is True

    monkeypatch.setattr(
        bridge.ledger,
        "audit_integrity",
        lambda: {
            "status": "reconciliation_required",
            "new_entries_allowed": False,
            "issues": [{"code": "cash_reservation_total_mismatch", "reference": "USDT"}],
        },
    )
    before = bridge.snapshot()
    with pytest.raises(RuntimeError, match="reconciliation required"):
        bridge.reserve_entry(
            event_id="blocked-reserve", reservation_id="blocked-order", amount="25",
        )
    assert bridge.snapshot() == before


def test_arbitrage_reservation_fails_closed_when_ledger_audit_raises(tmp_path, monkeypatch):
    bridge = make_bridge(tmp_path)

    def broken_audit():
        raise OSError("database unavailable")

    monkeypatch.setattr(bridge.ledger, "audit_integrity", broken_audit)
    readiness = bridge.get_execution_readiness()
    assert readiness["status"] == "reconciliation_required"
    assert readiness["new_entries_allowed"] is False
    assert readiness["issues"][0]["code"] == "ledger_audit_failed"
    with pytest.raises(RuntimeError, match="reconciliation required"):
        bridge.reserve_entry(
            event_id="audit-error-reserve", reservation_id="audit-error-order", amount="10",
        )
    assert bridge.snapshot()["cash"]["USDT"]["available"] == "200"



def test_restart_recovery_lists_all_nonterminal_pairs_in_creation_order(tmp_path):
    bridge = make_bridge(tmp_path)
    for suffix in ("a", "b"):
        bridge.reserve_entry(
            event_id=f"list-reserve-{suffix}",
            reservation_id=f"list-order-{suffix}",
            amount="30",
        )
        bridge.create_pair(
            event_id=f"list-create-{suffix}",
            pair_id=f"list-pair-{suffix}",
            reservation_id=f"list-order-{suffix}",
            symbol="BTCUSDT",
        )
    bridge.record_leg_fill(
        event_id="list-fill-a",
        pair_id="list-pair-a",
        leg="spot",
        fill_id="list-fill-a-id",
        notional="10",
        cash_consumption="8",
    )

    restarted = FundingArbitrageUnifiedLedger(
        UnifiedPaperPortfolioLedger(tmp_path / "unified.sqlite3")
    )
    recovered = restarted.list_open_pairs(limit=10)
    assert [pair["pair_id"] for pair in recovered] == ["list-pair-a", "list-pair-b"]
    assert recovered[0]["status"] == "opening"
    assert recovered[0]["spot_filled"] == "10"
    assert recovered[0]["reservation"]["remaining"] == "22"
    assert recovered[1]["status"] == "opening"
    assert recovered[1]["spot_filled"] == "0"
    assert all(pair["paper_only"] is True for pair in recovered)


def test_restart_recovery_pair_list_validates_limit(tmp_path):
    bridge = make_bridge(tmp_path)
    with pytest.raises(ValueError, match="limit"):
        bridge.list_open_pairs(limit=0)
    with pytest.raises(ValueError, match="limit"):
        bridge.list_open_pairs(limit=True)


def test_adapter_atomic_pair_entry_uses_unified_readiness_gate(tmp_path):
    bridge = make_bridge(tmp_path)
    result = bridge.reserve_pair_entry(
        reservation_event_id="adapter-atomic-reserve",
        pair_event_id="adapter-atomic-pair",
        reservation_id="adapter-atomic-reservation",
        pair_id="adapter-atomic-pair-id",
        symbol="BTCUSDT",
        amount="75",
    )
    assert result["status"] == "opening"
    assert bridge.snapshot()["cash"]["USDT"]["reserved"] == "75"
    assert bridge.get_pair_state(pair_id="adapter-atomic-pair-id")["status"] == "opening"


def test_adapter_atomic_pair_entry_fails_closed_on_unhealthy_ledger(tmp_path, monkeypatch):
    bridge = make_bridge(tmp_path)
    monkeypatch.setattr(
        bridge.ledger,
        "audit_integrity",
        lambda: {
            "status": "reconciliation_required",
            "new_entries_allowed": False,
            "issues": [{"code": "audit_blocked"}],
        },
    )
    before = bridge.snapshot()
    with pytest.raises(RuntimeError, match="reconciliation required"):
        bridge.reserve_pair_entry(
            reservation_event_id="adapter-blocked-reserve",
            pair_event_id="adapter-blocked-pair",
            reservation_id="adapter-blocked-reservation",
            pair_id="adapter-blocked-pair-id",
            symbol="BTCUSDT",
            amount="75",
        )
    assert bridge.snapshot() == before


def test_adapter_can_settle_fill_fee_from_shared_reservation(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.reserve_entry(
        event_id="fee-buffer-reserve", reservation_id="fee-buffer-order", amount="50",
    )
    result = bridge.record_reserved_fee(
        event_id="fee-buffer-debit", reservation_id="fee-buffer-order",
        execution_id="spot-open-fee", amount="1.25",
        order_id="paper-order-spot", position_id="paper-position-arb",
    )
    assert result["status"] == "applied"
    cash = bridge.snapshot()["cash"]["USDT"]
    assert cash["balance"] == "198.75"
    assert cash["reserved"] == "48.75"
    assert bridge.get_execution_readiness()["new_entries_allowed"] is True


def test_atomic_full_close_books_both_legs_cash_flows_and_releases_reserve(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.reserve_pair_entry(
        reservation_event_id="close-reserve-event",
        pair_event_id="close-pair-event",
        reservation_id="close-reservation",
        pair_id="close-pair",
        symbol="BTCUSDT",
        amount="100",
    )
    bridge.record_leg_fill(
        event_id="close-spot-entry", pair_id="close-pair", leg="spot",
        fill_id="close-spot-fill", notional="50", cash_consumption="40", quantity="0.5", average_price="100",
    )
    bridge.record_leg_fill(
        event_id="close-perp-entry", pair_id="close-pair", leg="perpetual",
        fill_id="close-perp-fill", notional="50.2", cash_consumption="40", quantity="0.5", average_price="100.4",
    )

    result = bridge.close_pair(
        event_id="close-pair-event-final",
        pair_id="close-pair",
        spot_closed_quantity="0.5",
        perpetual_closed_quantity="0.5",
        cash_flows=[
            {"event_id": "close-funding", "amount": "2", "flow_type": "funding_income", "reference_id": "funding-1"},
            {"event_id": "close-fee", "amount": "-1", "flow_type": "trading_fee", "reference_id": "exit-fee-1"},
            {"event_id": "close-borrow", "amount": "-0.2", "flow_type": "borrow_cost", "reference_id": "borrow-1"},
            {"event_id": "close-pnl", "amount": "3", "flow_type": "realized_pnl", "reference_id": "realized-close-1"},
        ],
    )

    assert result["status"] == "closed"
    assert result["released_reserve"] == "20"
    assert result["cash_flow_count"] == 4
    state = bridge.snapshot()
    assert Decimal(state["cash"]["USDT"]["balance"]) == Decimal("123.8")
    assert state["cash"]["USDT"]["reserved"] == "0"
    assert state["reservations"][0]["status"] == "released"
    recovered_pair = bridge.get_pair_state(pair_id="close-pair")
    assert recovered_pair["status"] == "closed"
    assert recovered_pair["closure"]["event_id"] == "close-pair-event-final"
    assert len(recovered_pair["closure"]["cash_flows"]) == 4
    assert len(recovered_pair["fill_details"]) == 2
    assert {item["leg"] for item in recovered_pair["fill_details"]} == {"spot", "perpetual"}
    assert bridge.ledger.audit_integrity()["status"] == "healthy"
    with sqlite3.connect(tmp_path / "unified.sqlite3") as db:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute(
                "UPDATE portfolio_arbitrage_closures_v2 SET spot_closed_quantity='1' WHERE pair_id='close-pair'"
            )
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute(
                "DELETE FROM portfolio_arbitrage_closures_v2 WHERE pair_id='close-pair'"
            )
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute(
                "UPDATE portfolio_arbitrage_leg_fill_details SET quantity='1' WHERE fill_id='close-spot-fill'"
            )

    replay = bridge.close_pair(
        event_id="close-pair-event-final",
        pair_id="close-pair",
        spot_closed_quantity="0.5",
        perpetual_closed_quantity="0.5",
        cash_flows=[
            {"event_id": "close-funding", "amount": "2", "flow_type": "funding_income", "reference_id": "funding-1"},
            {"event_id": "close-fee", "amount": "-1", "flow_type": "trading_fee", "reference_id": "exit-fee-1"},
            {"event_id": "close-borrow", "amount": "-0.2", "flow_type": "borrow_cost", "reference_id": "borrow-1"},
            {"event_id": "close-pnl", "amount": "3", "flow_type": "realized_pnl", "reference_id": "realized-close-1"},
        ],
    )
    assert replay["status"] == "duplicate"
    assert bridge.snapshot() == state


def test_atomic_close_rejects_partial_unwind_and_preserves_open_exposure(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.reserve_pair_entry(
        reservation_event_id="partial-close-reserve",
        pair_event_id="partial-close-pair-event",
        reservation_id="partial-close-reservation",
        pair_id="partial-close-pair",
        symbol="ETHUSDT",
        amount="100",
    )
    bridge.record_leg_fill(
        event_id="partial-close-spot-entry", pair_id="partial-close-pair", leg="spot",
        fill_id="partial-close-spot-fill", notional="50", cash_consumption="40", quantity="0.5", average_price="100",
    )
    bridge.record_leg_fill(
        event_id="partial-close-perp-entry", pair_id="partial-close-pair", leg="perpetual",
        fill_id="partial-close-perp-fill", notional="50", cash_consumption="40", quantity="0.5", average_price="100",
    )
    before = bridge.snapshot()
    with pytest.raises(ValueError, match="fully cover"):
        bridge.close_pair(
            event_id="partial-close-attempt",
            pair_id="partial-close-pair",
            spot_closed_quantity="0.25",
            perpetual_closed_quantity="0.5",
            cash_flows=[],
        )
    assert bridge.snapshot() == before
    assert bridge.get_pair_state(pair_id="partial-close-pair")["status"] == "balanced"


def test_atomic_close_rolls_back_all_cash_flows_when_a_later_debit_breaks_invariant(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.reserve_pair_entry(
        reservation_event_id="rollback-close-reserve",
        pair_event_id="rollback-close-pair-event",
        reservation_id="rollback-close-reservation",
        pair_id="rollback-close-pair",
        symbol="BTCUSDT",
        amount="100",
    )
    bridge.record_leg_fill(
        event_id="rollback-close-spot-entry", pair_id="rollback-close-pair", leg="spot",
        fill_id="rollback-close-spot-fill", notional="50", cash_consumption="40", quantity="0.5", average_price="100",
    )
    bridge.record_leg_fill(
        event_id="rollback-close-perp-entry", pair_id="rollback-close-pair", leg="perpetual",
        fill_id="rollback-close-perp-fill", notional="50", cash_consumption="40", quantity="0.5", average_price="100",
    )
    before = bridge.snapshot()
    with pytest.raises(ValueError, match="cash/reservation invariant"):
        bridge.close_pair(
            event_id="rollback-close-final",
            pair_id="rollback-close-pair",
            spot_closed_quantity="0.5",
            perpetual_closed_quantity="0.5",
            cash_flows=[
                {"event_id": "rollback-close-profit", "amount": "1", "flow_type": "realized_pnl", "reference_id": "profit"},
                {"event_id": "rollback-close-loss", "amount": "-1000", "flow_type": "realized_pnl", "reference_id": "loss"},
            ],
        )
    assert bridge.snapshot() == before
    assert bridge.get_pair_state(pair_id="rollback-close-pair")["status"] == "balanced"
    with pytest.raises(ValueError, match="does not exist"):
        bridge.ledger.get_event("rollback-close-profit")


def test_single_filled_leg_can_be_atomically_unwound_after_peer_leg_failure(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.reserve_pair_entry(
        reservation_event_id="single-leg-reserve",
        pair_event_id="single-leg-pair-event",
        reservation_id="single-leg-reservation",
        pair_id="single-leg-pair",
        symbol="BTCUSDT",
        amount="100",
    )
    bridge.record_leg_fill(
        event_id="single-leg-spot-fill-event",
        pair_id="single-leg-pair",
        leg="spot",
        fill_id="single-leg-spot-fill",
        notional="50",
        cash_consumption="40",
        quantity="0.5",
        average_price="100",
    )

    result = bridge.close_pair(
        event_id="single-leg-emergency-close",
        pair_id="single-leg-pair",
        spot_closed_quantity="0.5",
        perpetual_closed_quantity="0",
        cash_flows=[
            {"event_id": "single-leg-unwind-fee", "amount": "-0.5", "flow_type": "trading_fee", "reference_id": "emergency-unwind-fee"},
        ],
    )

    assert result["status"] == "closed"
    assert result["released_reserve"] == "60"
    assert bridge.get_pair_state(pair_id="single-leg-pair")["status"] == "closed"
    assert bridge.snapshot()["cash"]["USDT"]["balance"] == "159.5"
    assert bridge.snapshot()["cash"]["USDT"]["reserved"] == "0"
    assert bridge.ledger.audit_integrity()["status"] == "healthy"


def test_close_fails_closed_when_entry_fill_lacks_quantity_price_evidence(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.reserve_pair_entry(
        reservation_event_id="legacy-close-reserve",
        pair_event_id="legacy-close-pair-event",
        reservation_id="legacy-close-reservation",
        pair_id="legacy-close-pair",
        symbol="BTCUSDT",
        amount="100",
    )
    bridge.record_leg_fill(
        event_id="legacy-close-spot-entry",
        pair_id="legacy-close-pair",
        leg="spot",
        fill_id="legacy-close-spot-fill",
        notional="50",
        cash_consumption="40",
    )
    bridge.record_leg_fill(
        event_id="legacy-close-perp-entry",
        pair_id="legacy-close-pair",
        leg="perpetual",
        fill_id="legacy-close-perp-fill",
        notional="50",
        cash_consumption="40",
    )
    before = bridge.snapshot()
    with pytest.raises(ValueError, match="quantity and price details"):
        bridge.close_pair(
            event_id="legacy-close-attempt",
            pair_id="legacy-close-pair",
            spot_closed_quantity="0.5",
            perpetual_closed_quantity="0.5",
            cash_flows=[],
        )
    assert bridge.snapshot() == before
    assert bridge.get_pair_state(pair_id="legacy-close-pair")["status"] == "balanced"


def test_funding_cash_flow_is_linked_to_existing_arbitrage_pair(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.reserve_entry(
        event_id="pair-funding-reserve",
        reservation_id="pair-funding-reservation",
        amount="50",
    )
    bridge.create_pair(
        event_id="pair-funding-create",
        pair_id="pair-funding-id",
        reservation_id="pair-funding-reservation",
        symbol="BTCUSDT",
    )

    result = bridge.record_funding(
        event_id="pair-funding-cash-event",
        funding_event_id="BTCUSDT:funding:pair-linked",
        amount="0.75",
        pair_id="pair-funding-id",
    )

    assert result["status"] == "applied"
    payload = bridge.ledger.get_event("pair-funding-cash-event")["payload"]
    assert payload["pair_id"] == "pair-funding-id"
    assert bridge.ledger.audit_integrity()["status"] == "healthy"


def test_cash_flow_rejects_unknown_arbitrage_pair_reference(tmp_path):
    bridge = make_bridge(tmp_path)
    with pytest.raises(ValueError, match="unknown arbitrage pair"):
        bridge.record_funding(
            event_id="orphan-pair-funding",
            funding_event_id="BTCUSDT:funding:orphan",
            amount="0.5",
            pair_id="pair-does-not-exist",
        )
    assert bridge.snapshot()["cash"]["USDT"]["balance"] == "200"
    with pytest.raises(ValueError, match="does not exist"):
        bridge.ledger.get_event("orphan-pair-funding")


def test_pair_direction_metadata_is_durable_and_restored_with_fill_evidence(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.reserve_pair_entry(
        reservation_event_id="direction-reserve",
        pair_event_id="direction-create",
        reservation_id="direction-order",
        pair_id="direction-pair",
        symbol="BTCUSDT",
        amount="100",
    )
    recorded = bridge.set_pair_direction(
        event_id="direction-meta",
        pair_id="direction-pair",
        strategy_direction="spot_long_perpetual_short",
    )
    assert recorded["status"] == "recorded"
    assert recorded["spot_side"] == "BUY"
    assert recorded["perpetual_side"] == "SELL"
    bridge.record_leg_fill(
        event_id="direction-spot-fill",
        pair_id="direction-pair",
        leg="spot",
        fill_id="direction-spot-fill-id",
        notional="50",
        cash_consumption="50",
        quantity="0.0005",
        average_price="100000",
    )

    restarted = FundingArbitrageUnifiedLedger(
        UnifiedPaperPortfolioLedger(tmp_path / "unified.sqlite3")
    )
    state = restarted.get_pair_state(pair_id="direction-pair")
    assert state["pair_metadata"]["strategy_direction"] == "spot_long_perpetual_short"
    assert state["pair_metadata"]["spot_side"] == "BUY"
    assert state["pair_metadata"]["perpetual_side"] == "SELL"
    assert state["fill_details"][0]["quantity"] == "0.0005"


def test_pair_direction_metadata_rejects_invalid_or_late_direction(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.reserve_pair_entry(
        reservation_event_id="late-reserve",
        pair_event_id="late-create",
        reservation_id="late-order",
        pair_id="late-pair",
        symbol="ETHUSDT",
        amount="100",
    )
    with pytest.raises(ValueError, match="strategy_direction"):
        bridge.set_pair_direction(
            event_id="bad-direction",
            pair_id="late-pair",
            strategy_direction="long_both_legs",
        )
    bridge.record_leg_fill(
        event_id="late-spot-fill",
        pair_id="late-pair",
        leg="spot",
        fill_id="late-spot-fill-id",
        notional="50",
        cash_consumption="50",
        quantity="0.025",
        average_price="2000",
    )
    with pytest.raises(ValueError, match="before the first fill"):
        bridge.set_pair_direction(
            event_id="late-direction",
            pair_id="late-pair",
            strategy_direction="spot_short_perpetual_long",
        )


def test_pair_direction_metadata_is_immutable(tmp_path):
    bridge = make_bridge(tmp_path)
    bridge.reserve_pair_entry(
        reservation_event_id="immutable-reserve",
        pair_event_id="immutable-create",
        reservation_id="immutable-order",
        pair_id="immutable-pair",
        symbol="BTCUSDT",
        amount="100",
    )
    bridge.set_pair_direction(
        event_id="immutable-meta",
        pair_id="immutable-pair",
        strategy_direction="spot_short_perpetual_long",
    )
    with bridge.ledger._connect() as db:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute(
                "UPDATE portfolio_arbitrage_pair_metadata SET spot_side='BUY' WHERE pair_id='immutable-pair'"
            )
