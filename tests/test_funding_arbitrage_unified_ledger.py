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
    assert cash["balance"] == "161.9999999999999999999999999" or float(cash["balance"]) == 162.0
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
