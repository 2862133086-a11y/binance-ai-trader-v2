import time

import pytest

from backend.strategy.funding_rate_arbitrage import evaluate_funding_arbitrage
from backend.trading.funding_arbitrage_paper_trader import (
    FundingArbitragePaperTrader,
)
from backend.trading.funding_arbitrage_account_store import (
    FundingArbitrageAccountStore,
)


def candidate(rate=0.001, notional=80):
    now = int(time.time() * 1000)
    result = evaluate_funding_arbitrage(
        symbol="BTCUSDT",
        spot_price=100_000,
        perpetual_mark_price=100_000,
        predicted_funding_rate=rate,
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
        spot_borrow_rate_per_hour=0.00001,
        spot_borrow_available=True,
    )
    return result


def make_trader(**kwargs):
    return FundingArbitragePaperTrader(
        initial_balance=200,
        fee_rate=0.0002,
        slippage_rate=0.0001,
        max_notional_percent=0.5,
        **kwargs,
    )


def test_open_positive_funding_creates_two_hedged_legs():
    trader = make_trader()
    result = trader.open_position(
        candidate(),
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )

    assert result["status"] == "opened"
    assert result["spot_side"] == "long"
    assert result["perpetual_side"] == "short"
    assert result["mode"] == "paper_only"
    assert trader.get_state()["has_open_position"] is True


def test_open_rejects_non_candidate_and_duplicate_position():
    trader = make_trader()
    rejected = trader.open_position(
        {"status": "hold", "decision": "HOLD"},
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )
    assert rejected["status"] == "rejected"

    assert trader.open_position(
        candidate(), timestamp_ms=1_000,
        spot_reference_price=100_000, perpetual_reference_price=100_000,
    )["status"] == "opened"
    duplicate = trader.open_position(
        candidate(), timestamp_ms=2_000,
        spot_reference_price=100_000, perpetual_reference_price=100_000,
    )
    assert duplicate["status"] == "rejected"


def test_open_rejects_notional_above_account_cap():
    trader = make_trader()
    result = trader.open_position(
        candidate(notional=101),
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )
    assert result["status"] == "rejected"
    assert trader.position is None



def test_borrow_recall_forces_paper_close_of_both_hedged_legs():
    trader = make_trader(
        spot_borrow_available=True,
        spot_borrow_rate_per_hour=0.00001,
    )
    opened = trader.open_position(
        candidate(rate=-0.001),
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )
    assert opened["status"] == "opened"

    closed = trader.handle_spot_borrow_recall(
        timestamp_ms=2_000,
        spot_reference_price=100_100,
        perpetual_reference_price=100_100,
    )

    assert closed["status"] == "closed"
    assert closed["close_reason"] == "spot_borrow_recall"
    assert trader.position is None
    assert trader.history[-1]["close_reason"] == "spot_borrow_recall"


def test_borrow_recall_rejects_non_borrowed_or_missing_position():
    trader = make_trader()
    no_position = trader.handle_spot_borrow_recall(
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )
    assert no_position["status"] == "rejected"

    trader.open_position(
        candidate(),
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )
    not_borrowed = trader.handle_spot_borrow_recall(
        timestamp_ms=2_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )
    assert not_borrowed["status"] == "rejected"
    assert trader.position is not None


def test_negative_funding_requires_borrow_confirmation():
    trader = make_trader()
    result = trader.open_position(
        candidate(rate=-0.001),
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )
    assert result["status"] == "rejected"

    trader = make_trader(
        spot_borrow_available=True,
        spot_borrow_rate_per_hour=0.00001,
    )
    result = trader.open_position(
        candidate(rate=-0.001),
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )
    assert result["status"] == "opened"
    assert result["spot_side"] == "short"
    assert result["perpetual_side"] == "long"


def test_positive_funding_pays_short_perpetual_leg():
    trader = make_trader()
    trader.open_position(
        candidate(), timestamp_ms=1_000,
        spot_reference_price=100_000, perpetual_reference_price=100_000,
    )
    result = trader.settle_funding(
        funding_rate=0.001,
        mark_price=100_000,
        timestamp_ms=8 * 60 * 60 * 1000,
    )
    assert result["status"] == "settled"
    assert result["funding_cashflow_usdt"] > 0



def test_borrow_settlement_uses_effective_interval_rate_and_carries_forward():
    trader = make_trader(
        spot_borrow_available=True,
        spot_borrow_rate_per_hour=0.00001,
    )
    opened = trader.open_position(
        candidate(rate=-0.001),
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )
    assert opened["status"] == "opened"

    expected_first_borrow_cost = (
        trader.position["spot_quantity"] * 100_000 * 0.00002 * 8
    )
    first = trader.settle_funding(
        funding_rate=-0.001,
        mark_price=100_000,
        spot_price=100_000,
        timestamp_ms=8 * 60 * 60 * 1000 + 1_000,
        effective_spot_borrow_rate_per_hour=0.00002,
    )
    assert first["status"] == "settled"
    assert first["borrow_cost_usdt"] == pytest.approx(expected_first_borrow_cost)

    expected_second_borrow_cost = (
        trader.position["spot_quantity"] * 100_000 * 0.00002 * 4
    )
    second = trader.settle_funding(
        funding_rate=-0.001,
        mark_price=100_000,
        spot_price=100_000,
        timestamp_ms=12 * 60 * 60 * 1000 + 1_000,
    )
    assert second["status"] == "settled"
    assert second["borrow_cost_usdt"] == pytest.approx(expected_second_borrow_cost)
    assert trader.position["spot_borrow_rate_per_hour"] == pytest.approx(0.00002)
    assert len(trader.position["borrow_rate_events"]) == 3
    assert trader.position["borrow_rate_events"][-1]["source"] == "last_known_rate"


def test_invalid_borrow_rate_update_is_rejected_without_balance_change():
    trader = make_trader(
        spot_borrow_available=True,
        spot_borrow_rate_per_hour=0.00001,
    )
    trader.open_position(
        candidate(rate=-0.001),
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )
    balance_before = trader.balance
    result = trader.settle_funding(
        funding_rate=-0.001,
        mark_price=100_000,
        spot_price=100_000,
        timestamp_ms=8 * 60 * 60 * 1000 + 1_000,
        effective_spot_borrow_rate_per_hour=float("nan"),
    )
    assert result["status"] == "rejected"
    assert trader.balance == balance_before
    assert trader.position["funding_events"] == 0


def test_negative_funding_pays_long_perpetual_leg():
    trader = make_trader(
        spot_borrow_available=True,
        spot_borrow_rate_per_hour=0.00001,
    )
    trader.open_position(
        candidate(rate=-0.001), timestamp_ms=1_000,
        spot_reference_price=100_000, perpetual_reference_price=100_000,
    )
    result = trader.settle_funding(
        funding_rate=-0.001,
        mark_price=100_000,
        spot_price=99_000,
        timestamp_ms=8 * 60 * 60 * 1000,
    )
    assert result["status"] == "settled"
    assert result["funding_cashflow_usdt"] > 0
    assert result["borrow_cost_usdt"] > 0


def test_settlement_rejects_duplicate_timestamp_without_mutation():
    trader = make_trader()
    trader.open_position(
        candidate(), timestamp_ms=1_000,
        spot_reference_price=100_000, perpetual_reference_price=100_000,
    )
    first = trader.settle_funding(
        funding_rate=0.001, mark_price=100_000,
        timestamp_ms=8 * 60 * 60 * 1000,
    )
    before = trader.balance
    second = trader.settle_funding(
        funding_rate=0.001, mark_price=100_000,
        timestamp_ms=8 * 60 * 60 * 1000,
    )
    assert first["status"] == "settled"
    assert second["status"] == "rejected"
    assert trader.balance == before


def test_borrow_rate_interval_schedule_prices_each_contiguous_segment():
    trader = make_trader(spot_borrow_available=True)
    opened = trader.open_position(
        candidate(rate=-0.001), timestamp_ms=1_000,
        spot_reference_price=100_000, perpetual_reference_price=100_000,
    )
    assert opened["status"] == "opened"
    quantity = trader.position["spot_quantity"]
    first_end = 3_601_000
    final_end = 10_801_000
    result = trader.settle_funding(
        funding_rate=-0.001,
        mark_price=100_000,
        spot_price=100_000,
        timestamp_ms=final_end,
        spot_borrow_rate_intervals=[
            {"start_time_ms": 1_000, "end_time_ms": first_end, "rate_per_hour": 0.00001},
            {"start_time_ms": first_end, "end_time_ms": final_end, "rate_per_hour": 0.00003},
        ],
    )
    expected = quantity * 100_000 * (0.00001 * 1 + 0.00003 * 2)
    assert result["status"] == "settled"
    assert result["borrow_cost_usdt"] == pytest.approx(expected)
    assert trader.position["spot_borrow_rate_per_hour"] == pytest.approx(0.00003)
    events = trader.position["borrow_rate_events"][-2:]
    assert events[0]["end_time_ms"] == events[1]["start_time_ms"]
    assert sum(item["borrow_cost_usdt"] for item in events) == pytest.approx(expected)
    assert all(item["spot_price_usdt"] == 100_000 for item in events)


@pytest.mark.parametrize(
    "intervals",
    [
        [{"start_time_ms": 1_001, "end_time_ms": 10_801_000, "rate_per_hour": 0.00001}],
        [
            {"start_time_ms": 1_000, "end_time_ms": 3_601_000, "rate_per_hour": 0.00001},
            {"start_time_ms": 3_600_999, "end_time_ms": 10_801_000, "rate_per_hour": 0.00003},
        ],
        [{"start_time_ms": 1_000, "end_time_ms": 3_601_000, "rate_per_hour": 0.00001}],
    ],
)
def test_borrow_rate_interval_schedule_rejects_gaps_overlaps_or_incomplete_coverage(intervals):
    trader = make_trader(spot_borrow_available=True)
    trader.open_position(
        candidate(rate=-0.001), timestamp_ms=1_000,
        spot_reference_price=100_000, perpetual_reference_price=100_000,
    )
    balance_before = trader.balance
    result = trader.settle_funding(
        funding_rate=-0.001,
        mark_price=100_000,
        spot_price=100_000,
        timestamp_ms=10_801_000,
        spot_borrow_rate_intervals=intervals,
    )
    assert result["status"] == "rejected"
    assert trader.balance == balance_before
    assert trader.position["funding_events"] == 0
    assert trader.position["last_accounting_timestamp_ms"] == 1_000


def test_borrow_rate_interval_schedule_rejects_mixed_scalar_rate():
    trader = make_trader(spot_borrow_available=True)
    trader.open_position(
        candidate(rate=-0.001), timestamp_ms=1_000,
        spot_reference_price=100_000, perpetual_reference_price=100_000,
    )
    result = trader.settle_funding(
        funding_rate=-0.001,
        mark_price=100_000,
        spot_price=100_000,
        timestamp_ms=3_601_000,
        effective_spot_borrow_rate_per_hour=0.00001,
        spot_borrow_rate_intervals=[
            {"start_time_ms": 1_000, "end_time_ms": 3_601_000, "rate_per_hour": 0.00001},
        ],
    )
    assert result["status"] == "rejected"


def test_funding_event_id_prevents_duplicate_settlement_even_with_new_processing_timestamp():
    trader = make_trader()
    trader.open_position(candidate(), timestamp_ms=1_000, spot_reference_price=100_000, perpetual_reference_price=100_000)
    event_id = "BTCUSDT:funding:28800000"
    first = trader.settle_funding(funding_rate=0.001, mark_price=100_000, timestamp_ms=8 * 60 * 60 * 1000, funding_event_id=event_id)
    balance_after_first = trader.balance
    replay = trader.settle_funding(funding_rate=0.001, mark_price=100_000, timestamp_ms=9 * 60 * 60 * 1000, funding_event_id=event_id)
    assert first["status"] == "settled" and first["idempotent_replay"] is False
    assert replay["status"] == "settled" and replay["idempotent_replay"] is True
    assert replay["funding_cashflow_usdt"] == 0
    assert trader.balance == balance_after_first
    assert trader.position["funding_events"] == 1


def test_invalid_settlement_does_not_mutate_legacy_position_snapshot():
    trader = make_trader()
    trader.open_position(
        candidate(), timestamp_ms=1_000,
        spot_reference_price=100_000, perpetual_reference_price=100_000,
    )
    trader.position.pop("settled_funding_event_ids")
    balance_before = trader.balance
    result = trader.settle_funding(
        funding_rate=float("nan"),
        mark_price=100_000,
        timestamp_ms=8 * 60 * 60 * 1000,
        funding_event_id="BTCUSDT:funding:28800000",
    )
    assert result["status"] == "rejected"
    assert trader.balance == balance_before
    assert "settled_funding_event_ids" not in trader.position


def test_funding_event_idempotency_survives_restart(tmp_path):
    store = FundingArbitrageAccountStore(str(tmp_path / "funding-event.sqlite3"))
    try:
        trader = make_trader(state_store=store, account_key="funding-event")
        trader.open_position(candidate(), timestamp_ms=1_000, spot_reference_price=100_000, perpetual_reference_price=100_000)
        event_id = "BTCUSDT:funding:28800000"
        trader.settle_funding(funding_rate=0.001, mark_price=100_000, timestamp_ms=8 * 60 * 60 * 1000, funding_event_id=event_id)
        balance_after_first = trader.balance
        recovered = make_trader(state_store=store, account_key="funding-event")
        replay = recovered.settle_funding(funding_rate=0.001, mark_price=100_000, timestamp_ms=9 * 60 * 60 * 1000, funding_event_id=event_id)
        assert replay["idempotent_replay"] is True
        assert recovered.balance == balance_after_first
        assert recovered.position["funding_events"] == 1
    finally:
        store.close()


def test_funding_event_ledger_rolls_back_when_snapshot_persistence_fails():
    class FailingStore:
        def __init__(self):
            self.calls = 0

        def load_snapshot(self, account_key):
            return None

        def save_snapshot(self, account_key, state, *, expected_version):
            self.calls += 1
            if self.calls <= 2:
                return self.calls
            raise RuntimeError("disk unavailable")

    store = FailingStore()
    trader = make_trader(state_store=store)
    opened = trader.open_position(
        candidate(), timestamp_ms=1_000,
        spot_reference_price=100_000, perpetual_reference_price=100_000,
    )
    assert opened["status"] == "opened"
    balance_before = trader.balance
    position_before = dict(trader.position)
    result = trader.settle_funding(
        funding_rate=0.001,
        mark_price=100_000,
        timestamp_ms=8 * 60 * 60 * 1000,
        funding_event_id="BTCUSDT:funding:28800000",
    )
    assert result["status"] == "rejected"
    assert "持久化失败" in result["reason"]
    assert trader.balance == balance_before
    assert trader.position["funding_events"] == position_before["funding_events"] == 0
    assert trader.position["settled_funding_event_ids"] == []
    assert trader.position["last_accounting_timestamp_ms"] == 1_000


def test_funding_event_ids_are_scoped_to_each_new_position():
    trader = make_trader()
    trader.open_position(candidate(), timestamp_ms=1_000, spot_reference_price=100_000, perpetual_reference_price=100_000)
    first_id = trader.position["position_id"]
    event_id = "BTCUSDT:funding:28800000"
    trader.settle_funding(funding_rate=0.001, mark_price=100_000, timestamp_ms=8 * 60 * 60 * 1000, funding_event_id=event_id)
    trader.close_position(timestamp_ms=8 * 60 * 60 * 1000 + 1, spot_reference_price=100_000, perpetual_reference_price=100_000)
    trader.open_position(candidate(), timestamp_ms=9 * 60 * 60 * 1000, spot_reference_price=100_000, perpetual_reference_price=100_000)
    assert trader.position["position_id"] != first_id
    assert trader.position["settled_funding_event_ids"] == []


def test_close_records_final_borrow_rate_interval_and_total_cost():
    trader = make_trader(spot_borrow_available=True, spot_borrow_rate_per_hour=0.00002)
    opening_candidate = candidate(rate=-0.001)
    opening_candidate["spot_borrow_rate_per_hour"] = 0.00002
    opened = trader.open_position(
        opening_candidate, timestamp_ms=1_000,
        spot_reference_price=100_000, perpetual_reference_price=100_000,
    )
    assert opened["status"] == "opened"
    quantity = trader.position["spot_quantity"]
    closed_at = 3_601_000
    result = trader.close_position(
        timestamp_ms=closed_at,
        spot_reference_price=101_000,
        perpetual_reference_price=99_000,
        reason="borrow_interval_audit",
    )
    expected = quantity * 101_000 * 0.00002
    assert result["status"] == "closed"
    assert result["final_borrow_cost_usdt"] == pytest.approx(round(expected, 8))
    assert result["total_borrow_cost_usdt"] == pytest.approx(round(expected, 8))
    event = result["final_borrow_rate_event"]
    assert event["start_time_ms"] == 1_000
    assert event["end_time_ms"] == closed_at
    assert event["effective_rate_per_hour"] == pytest.approx(0.00002)
    assert event["borrow_cost_usdt"] == pytest.approx(expected)
    assert event["spot_price_usdt"] == 101_000
    assert event["source"] == "final_close_interval_last_known_rate"


def test_close_is_atomic_when_one_leg_quote_is_invalid():
    trader = make_trader()
    trader.open_position(
        candidate(), timestamp_ms=1_000,
        spot_reference_price=100_000, perpetual_reference_price=100_000,
    )
    before = trader.get_state()
    result = trader.close_position(
        timestamp_ms=2_000,
        spot_reference_price=100_100,
        perpetual_reference_price=float("nan"),
    )
    assert result["status"] == "rejected"
    assert trader.get_state()["has_open_position"] is True
    assert trader.get_state()["position"] == before["position"]


def test_close_records_net_pnl_and_reconciles_balance():
    trader = make_trader()
    trader.open_position(
        candidate(), timestamp_ms=1_000,
        spot_reference_price=100_000, perpetual_reference_price=100_000,
    )
    trader.settle_funding(
        funding_rate=0.001, mark_price=100_000,
        timestamp_ms=8 * 60 * 60 * 1000,
    )
    before = trader.balance
    result = trader.close_position(
        timestamp_ms=8 * 60 * 60 * 1000 + 1,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )
    assert result["status"] == "closed"
    assert result["mode"] == "paper_only"
    assert trader.position is None
    assert len(trader.history) == 1
    assert abs(
        trader.balance - (200 + result["net_pnl_usdt"])
    ) < 1e-7
    assert trader.balance != before



def test_close_event_identity_distinguishes_reopened_positions():
    trader = make_trader()
    first_open = trader.open_position(
        candidate(),
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )
    assert first_open["status"] == "opened"
    first_close = trader.close_position(
        timestamp_ms=5_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
        reason="manual_paper_close",
    )
    assert first_close["status"] == "closed"

    # 即使恢复/导入的时间轴出现相同开仓时间，也必须使用独立仓位ID。
    second_open = trader.open_position(
        candidate(),
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )
    assert second_open["status"] == "opened"
    second_close = trader.close_position(
        timestamp_ms=5_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
        reason="manual_paper_close",
    )
    assert second_close["status"] == "closed"
    assert second_close.get("idempotent_replay") is not True
    assert len(trader.history) == 2
    assert trader.history[0]["close_event_id"] != trader.history[1]["close_event_id"]


def test_close_rejects_time_reversal():
    trader = make_trader()
    trader.open_position(
        candidate(), timestamp_ms=10_000,
        spot_reference_price=100_000, perpetual_reference_price=100_000,
    )
    result = trader.close_position(
        timestamp_ms=9_999,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )
    assert result["status"] == "rejected"
    assert trader.position is not None


def test_mark_to_market_reports_combined_hedged_pnl():
    trader = make_trader()
    trader.open_position(
        candidate(), timestamp_ms=1_000,
        spot_reference_price=100_000, perpetual_reference_price=100_000,
    )
    state = trader.get_state(
        spot_price=101_000,
        perpetual_price=101_000,
    )
    assert state["mark_status"] == "success"
    assert "unrealized_net_pnl_usdt" in state


def test_invalid_account_configuration_is_rejected():
    import pytest

    with pytest.raises(ValueError):
        FundingArbitragePaperTrader(initial_balance=0)

def test_negative_funding_settlement_requires_spot_price_for_borrow_cost():
    trader = make_trader(
        spot_borrow_available=True,
        spot_borrow_rate_per_hour=0.00001,
    )
    trader.open_position(
        candidate(rate=-0.001), timestamp_ms=1_000,
        spot_reference_price=100_000, perpetual_reference_price=100_000,
    )
    before = trader.balance
    result = trader.settle_funding(
        funding_rate=-0.001,
        mark_price=100_000,
        timestamp_ms=8 * 60 * 60 * 1000,
    )

    assert result["status"] == "rejected"
    assert trader.balance == before
    assert trader.position["funding_events"] == 0

def test_standalone_emergency_cost_records_insolvency_and_blocks_new_entries():
    trader = make_trader()
    result = trader.record_standalone_execution_cost(
        201,
        reason="test_emergency_overrun",
        timestamp_ms=1_000,
    )

    assert result["status"] == "recorded"
    assert trader.balance == -1
    assert trader.bankrupt is True
    assert trader.get_state()["bankrupt"] is True
    assert trader.get_state()["execution_event_count"] == 1

    rejected = trader.open_position(
        candidate(),
        timestamp_ms=1_001,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )
    assert rejected["status"] == "rejected"
    assert "破产" in rejected["reason"]


def test_bankrupt_arbitrage_account_persists_and_restores(tmp_path):
    store = FundingArbitrageAccountStore(str(tmp_path / "bankrupt.sqlite3"))
    try:
        trader = make_trader(state_store=store, account_key="bankrupt-account")
        result = trader.record_standalone_execution_cost(
            201,
            reason="persisted_emergency_overrun",
            timestamp_ms=1_000,
        )
        assert result["status"] == "recorded"
        assert trader.balance == -1
        assert trader.bankrupt is True

        recovered = make_trader(
            state_store=store,
            account_key="bankrupt-account",
        )
        assert recovered.balance == -1
        assert recovered.bankrupt is True
        assert recovered.get_state()["bankrupt"] is True
    finally:
        store.close()


def test_position_adjustment_cost_can_record_overrun_without_losing_open_position():
    trader = make_trader()
    opened = trader.open_position(
        candidate(),
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )
    assert opened["status"] == "opened"

    result = trader.record_execution_adjustment_cost(
        500,
        reason="extreme_residual_unwind_cost",
    )

    assert result["status"] == "recorded"
    assert trader.balance < 0
    assert trader.bankrupt is True
    assert trader.position is not None

def test_standalone_emergency_cost_can_be_booked_while_another_position_is_open():
    trader = make_trader()
    opened = trader.open_position(
        candidate(), timestamp_ms=1_000,
        spot_reference_price=100_000, perpetual_reference_price=100_000,
    )
    assert opened["status"] == "opened"
    before = trader.balance
    position_before = dict(trader.position)

    result = trader.record_standalone_execution_cost(
        0.1,
        reason="separate_unhedged_order",
        timestamp_ms=1_001,
    )

    assert result["status"] == "recorded"
    assert trader.balance == before - 0.1
    assert trader.position == position_before
    assert trader.get_state()["execution_event_count"] == 1

def test_paper_account_restores_open_position_settlements_and_closed_history(tmp_path):
    store = FundingArbitrageAccountStore(str(tmp_path / "paper.sqlite3"))
    try:
        trader = make_trader(state_store=store, account_key="funding-arb")
        opened = trader.open_position(
            candidate(),
            timestamp_ms=1_000,
            spot_reference_price=100_000,
            perpetual_reference_price=100_000,
        )
        assert opened["status"] == "opened"
        opened_balance = trader.balance

        restarted = make_trader(state_store=store, account_key="funding-arb")
        assert restarted.position is not None
        assert restarted.balance == opened_balance
        assert restarted.get_state()["persistence_enabled"] is True

        settled = restarted.settle_funding(
            funding_rate=0.001,
            mark_price=100_000,
            timestamp_ms=2_000,
        )
        assert settled["status"] == "settled"
        closed = restarted.close_position(
            timestamp_ms=3_000,
            spot_reference_price=101_000,
            perpetual_reference_price=99_000,
            reason="persistence_test",
        )
        assert closed["status"] == "closed"

        final_balance = restarted.balance
        recovered = make_trader(state_store=store, account_key="funding-arb")
        assert recovered.position is None
        assert recovered.balance == final_balance
        assert len(recovered.history) == 1
        assert recovered.history[0]["close_reason"] == "persistence_test"
    finally:
        store.close()



def test_paper_account_restores_variable_borrow_rate_ledger(tmp_path):
    store = FundingArbitrageAccountStore(str(tmp_path / "borrow-paper.sqlite3"))
    try:
        trader = make_trader(
            spot_borrow_available=True,
            spot_borrow_rate_per_hour=0.00001,
            state_store=store,
            account_key="borrow-ledger",
        )
        opened = trader.open_position(
            candidate(rate=-0.001),
            timestamp_ms=1_000,
            spot_reference_price=100_000,
            perpetual_reference_price=100_000,
        )
        assert opened["status"] == "opened"
        settled = trader.settle_funding(
            funding_rate=-0.001,
            mark_price=100_000,
            spot_price=100_000,
            timestamp_ms=8 * 60 * 60 * 1000 + 1_000,
            effective_spot_borrow_rate_per_hour=0.00002,
        )
        assert settled["status"] == "settled"

        recovered = make_trader(
            spot_borrow_available=True,
            spot_borrow_rate_per_hour=0.00001,
            state_store=store,
            account_key="borrow-ledger",
        )
        assert recovered.position["spot_borrow_rate_per_hour"] == pytest.approx(0.00002)
        assert len(recovered.position["borrow_rate_events"]) == 2
        assert recovered.position["borrow_rate_events"][-1]["effective_rate_per_hour"] == pytest.approx(0.00002)
    finally:
        store.close()


def test_paper_account_persists_standalone_emergency_events(tmp_path):
    store = FundingArbitrageAccountStore(str(tmp_path / "paper.sqlite3"))
    try:
        trader = make_trader(state_store=store, account_key="funding-arb")
        result = trader.record_standalone_execution_cost(
            0.01,
            reason="unhedged_test",
            timestamp_ms=1_000,
        )
        assert result["status"] == "recorded"

        recovered = make_trader(state_store=store, account_key="funding-arb")
        assert recovered.balance == trader.balance
        assert len(recovered.execution_events) == 1
        assert recovered.execution_events[0]["reason"] == "unhedged_test"
    finally:
        store.close()


def test_paper_account_persistence_failure_rolls_back_in_memory_open():
    class FailingStore:
        def __init__(self):
            self.calls = 0

        def load_snapshot(self, account_key):
            return None

        def save_snapshot(self, account_key, state, *, expected_version):
            self.calls += 1
            if self.calls == 1:
                return 1
            raise RuntimeError("disk unavailable")

    store = FailingStore()
    trader = make_trader(state_store=store)
    result = trader.open_position(
        candidate(),
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_000,
    )

    assert result["status"] == "rejected"
    assert "持久化失败" in result["reason"]
    assert trader.position is None
    assert trader.balance == 200


def test_paper_account_optimistic_version_prevents_lost_updates(tmp_path):
    store = FundingArbitrageAccountStore(str(tmp_path / "paper.sqlite3"))
    try:
        first = make_trader(state_store=store, account_key="funding-arb")
        second = make_trader(state_store=store, account_key="funding-arb")

        opened = first.open_position(
            candidate(),
            timestamp_ms=1_000,
            spot_reference_price=100_000,
            perpetual_reference_price=100_000,
        )
        assert opened["status"] == "opened"

        stale_open = second.open_position(
            candidate(),
            timestamp_ms=1_000,
            spot_reference_price=100_000,
            perpetual_reference_price=100_000,
        )
        assert stale_open["status"] == "rejected"
        assert "版本冲突" in stale_open["reason"]
        assert second.position is None
        assert second.balance == 200
    finally:
        store.close()


def test_paper_account_rejects_restart_with_different_risk_configuration(tmp_path):
    store = FundingArbitrageAccountStore(str(tmp_path / "paper.sqlite3"))
    try:
        make_trader(state_store=store, account_key="funding-arb")
        with pytest.raises(ValueError, match="配置不匹配"):
            FundingArbitragePaperTrader(
                initial_balance=200,
                fee_rate=0.0003,
                slippage_rate=0.0001,
                max_notional_percent=0.5,
                state_store=store,
                account_key="funding-arb",
            )
    finally:
        store.close()



def test_open_rejects_integer_price_that_overflows_float_conversion():
    trader = make_trader()
    result = trader.open_position(
        candidate(),
        timestamp_ms=1_000,
        spot_reference_price=10 ** 10000,
        perpetual_reference_price=100_000,
    )
    assert result["status"] == "rejected"
    assert trader.position is None
    assert trader.balance == 200


def test_negative_equity_open_position_restores_and_can_still_be_closed(tmp_path):
    store = FundingArbitrageAccountStore(str(tmp_path / "negative-open-position.sqlite3"))
    try:
        trader = make_trader(
            state_store=store,
            account_key="negative-open-position",
            spot_borrow_available=True,
        )
        short_spot_candidate = candidate(rate=-0.001)
        short_spot_candidate["spot_borrow_rate_per_hour"] = 1.0
        opened = trader.open_position(
            short_spot_candidate,
            timestamp_ms=1_000,
            spot_reference_price=100_000,
            perpetual_reference_price=100_000,
        )
        assert opened["status"] == "opened"

        settled = trader.settle_funding(
            funding_rate=0,
            mark_price=100_000,
            spot_price=100_000,
            timestamp_ms=10_801_000,
        )
        assert settled["status"] == "settled"
        assert trader.balance < 0
        assert trader.bankrupt is True
        assert trader.position is not None

        recovered = make_trader(
            state_store=store,
            account_key="negative-open-position",
            spot_borrow_available=True,
        )
        assert recovered.balance < 0
        assert recovered.bankrupt is True
        assert recovered.position is not None

        closed = recovered.close_position(
            timestamp_ms=14_401_000,
            spot_reference_price=100_000,
            perpetual_reference_price=100_000,
        )
        assert closed["status"] == "closed"
        assert recovered.position is None
        assert recovered.balance < 0
        assert recovered.bankrupt is True
    finally:
        store.close()



def test_funding_settlement_duplicate_is_rejected_after_account_restore(tmp_path):
    store = FundingArbitrageAccountStore(str(tmp_path / "funding-idempotency.sqlite3"))
    try:
        trader = make_trader(state_store=store, account_key="funding-idempotency")
        opened = trader.open_position(
            candidate(),
            timestamp_ms=1_000,
            spot_reference_price=100_000,
            perpetual_reference_price=100_000,
        )
        assert opened["status"] == "opened"

        funding_timestamp = 8 * 60 * 60 * 1000
        first = trader.settle_funding(
            funding_rate=0.001,
            mark_price=100_000,
            timestamp_ms=funding_timestamp,
        )
        assert first["status"] == "settled"
        balance_after_settlement = trader.balance

        recovered = make_trader(
            state_store=store,
            account_key="funding-idempotency",
        )
        duplicate = recovered.settle_funding(
            funding_rate=0.001,
            mark_price=100_000,
            timestamp_ms=funding_timestamp,
        )
        assert duplicate["status"] == "rejected"
        assert recovered.balance == balance_after_settlement
        assert recovered.position["funding_events"] == 1

        next_period = recovered.settle_funding(
            funding_rate=0.001,
            mark_price=100_000,
            timestamp_ms=funding_timestamp + 8 * 60 * 60 * 1000,
        )
        assert next_period["status"] == "settled"
        assert recovered.position["funding_events"] == 2
    finally:
        store.close()


def test_borrow_recall_close_is_idempotent_after_restart(tmp_path):
    store = FundingArbitrageAccountStore(str(tmp_path / "borrow-recall-idempotency.sqlite3"))
    try:
        trader = make_trader(
            state_store=store,
            account_key="borrow-recall-idempotency",
            spot_borrow_available=True,
            spot_borrow_rate_per_hour=0.00001,
        )
        opened = trader.open_position(
            candidate(rate=-0.001),
            timestamp_ms=1_000,
            spot_reference_price=100_000,
            perpetual_reference_price=100_000,
        )
        assert opened["status"] == "opened"
        first = trader.handle_spot_borrow_recall(
            timestamp_ms=2_000,
            spot_reference_price=100_100,
            perpetual_reference_price=100_100,
        )
        assert first["status"] == "closed"
        assert first["final_borrow_rate_event"]["end_time_ms"] == 2_000
        assert first["final_borrow_rate_event"]["spot_price_usdt"] == 100_100
        assert first["total_borrow_cost_usdt"] == pytest.approx(
            first["borrow_cost_usdt"] + first["final_borrow_cost_usdt"]
        )
        balance_after_close = trader.balance

        recovered = make_trader(
            state_store=store,
            account_key="borrow-recall-idempotency",
            spot_borrow_available=True,
            spot_borrow_rate_per_hour=0.00001,
        )
        replay = recovered.handle_spot_borrow_recall(
            timestamp_ms=2_000,
            spot_reference_price=100_100,
            perpetual_reference_price=100_100,
        )
        assert replay["status"] == "closed"
        assert replay["idempotent_replay"] is True
        assert replay["final_borrow_rate_event"] == first["final_borrow_rate_event"]
        assert replay["total_borrow_cost_usdt"] == first["total_borrow_cost_usdt"]
        assert recovered.balance == balance_after_close
        assert len(recovered.history) == 1
        assert recovered.position is None
    finally:
        store.close()


def test_execution_cost_event_ids_prevent_duplicate_debits_after_restart(tmp_path):
    store = FundingArbitrageAccountStore(str(tmp_path / "execution-event-idempotency.sqlite3"))
    try:
        trader = make_trader(
            state_store=store,
            account_key="execution-event-idempotency",
        )
        opened = trader.open_position(
            candidate(),
            timestamp_ms=1_000,
            spot_reference_price=100_000,
            perpetual_reference_price=100_000,
        )
        assert opened["status"] == "opened"

        adjustment = trader.record_execution_adjustment_cost(
            0.25,
            reason="residual_unwind",
            event_id="BTCUSDT:1000:residual_adjustment",
        )
        assert adjustment["status"] == "recorded"
        balance_after_adjustment = trader.balance

        recovered = make_trader(
            state_store=store,
            account_key="execution-event-idempotency",
        )
        adjustment_replay = recovered.record_execution_adjustment_cost(
            0.25,
            reason="residual_unwind",
            event_id="BTCUSDT:1000:residual_adjustment",
        )
        assert adjustment_replay["idempotent_replay"] is True
        assert recovered.balance == balance_after_adjustment

        standalone = recovered.record_standalone_execution_cost(
            0.1,
            reason="separate_unhedged_order",
            timestamp_ms=2_000,
            event_id="BTCUSDT:2000:emergency_unwind",
        )
        balance_after_standalone = recovered.balance
        standalone_replay = recovered.record_standalone_execution_cost(
            0.1,
            reason="separate_unhedged_order",
            timestamp_ms=2_000,
            event_id="BTCUSDT:2000:emergency_unwind",
        )
        assert standalone["status"] == "recorded"
        assert standalone_replay["idempotent_replay"] is True
        assert recovered.balance == balance_after_standalone
        assert recovered.balance == balance_after_adjustment - 0.1
    finally:
        store.close()
