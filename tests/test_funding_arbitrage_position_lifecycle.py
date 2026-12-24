from backend.trading.funding_arbitrage_paper_trader import FundingArbitragePaperTrader
from backend.trading.funding_arbitrage_risk_controller import FundingArbitrageRiskController
from backend.trading.funding_arbitrage_position_lifecycle import (
    FundingArbitragePositionLifecycleRuntime,
)


def position():
    return {
        "position_id": "BTCUSDT:test-position",
        "symbol": "BTCUSDT",
        "direction": "spot_long_perpetual_short",
        "spot_side": "long",
        "perpetual_side": "short",
        "spot_quantity": 0.0008,
        "perpetual_quantity": 0.0008,
        "spot_entry_price": 100_000.0,
        "perpetual_entry_price": 100_010.0,
        "spot_notional_usdt": 80.0,
        "perpetual_notional_usdt": 80.008,
        "opening_fees_usdt": 0.16,
        "funding_income_usdt": 0.0,
        "borrow_cost_usdt": 0.0,
        "execution_adjustment_cost_usdt": 0.0,
        "opened_at_ms": 1_000,
        "last_accounting_timestamp_ms": 1_000,
        "funding_events": 0,
        "settled_funding_event_ids": [],
    }


class FakeSettlementScheduler:
    def __init__(self, trader, result=None):
        self.paper_trader = trader
        self.result = result or {"status": "no_new_events", "mode": "paper_only"}
        self.calls = 0

    def run_once(self):
        self.calls += 1
        return self.result


def snapshot(spot=100_000.0, perpetual=100_010.0, spot_time=2_000, perp_time=2_000):
    return {
        "status": "success",
        "symbol": "BTCUSDT",
        "spot_price": spot,
        "perpetual_mark_price": perpetual,
        "spot_observed_at_ms": spot_time,
        "perpetual_observed_at_ms": perp_time,
    }


def make_runtime(trader, market=None, margin=None, settlement=None):
    scheduler = FakeSettlementScheduler(trader, settlement)
    runtime = FundingArbitragePositionLifecycleRuntime(
        trader,
        scheduler,
        FundingArbitrageRiskController(trader),
        market_snapshot_fetcher=lambda symbol: market or snapshot(),
        margin_provider=lambda position, account, market_data: margin or {
            "margin_equity_usdt": 200.0,
            "maintenance_margin_usdt": 5.0,
        },
        clock=lambda: 2_000,
    )
    return runtime, scheduler


def test_lifecycle_runtime_monitors_open_position_without_opening_new_one():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    trader.position = position()
    runtime, scheduler = make_runtime(trader)

    result = runtime.run_once()

    assert result["status"] == "monitored"
    assert result["risk"]["decision"] == "HOLD"
    assert trader.position is not None
    assert scheduler.calls == 1
    assert result["live_trading_enabled"] is False


def test_lifecycle_runtime_closes_both_paper_legs_when_basis_risk_triggers():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    trader.position = position()
    runtime, _ = make_runtime(trader, market=snapshot(perpetual=102_000.0))

    result = runtime.run_once()

    assert result["status"] == "monitored"
    assert result["risk"]["decision"] == "EXIT_REQUIRED"
    assert result["risk"]["action"] == "paper_position_closed"
    assert trader.position is None
    assert len(trader.history) == 1


def test_lifecycle_runtime_pauses_when_market_snapshot_is_unavailable():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    trader.position = position()
    runtime, scheduler = make_runtime(
        trader,
        market={"status": "error", "symbol": "BTCUSDT"},
    )

    result = runtime.run_once()

    assert result["status"] == "pause_and_refresh"
    assert trader.position is not None
    assert scheduler.calls == 1


def test_lifecycle_runtime_pauses_when_margin_context_is_missing():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    trader.position = position()
    runtime, _ = make_runtime(trader, margin={"margin_equity_usdt": 200.0})

    result = runtime.run_once()

    assert result["status"] == "reconciliation_required"
    assert result["automatic_retry_allowed"] is False
    assert trader.position is not None


def test_lifecycle_runtime_does_not_monitor_without_position():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    runtime, scheduler = make_runtime(trader)

    result = runtime.run_once()

    assert result["status"] == "no_position"
    assert scheduler.calls == 0


def test_lifecycle_runtime_rejects_scheduler_bound_to_another_account():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    other = FundingArbitragePaperTrader(initial_balance=200)
    try:
        FundingArbitragePositionLifecycleRuntime(
            trader,
            FakeSettlementScheduler(other),
            FundingArbitrageRiskController(trader),
            market_snapshot_fetcher=lambda symbol: snapshot(),
            margin_provider=lambda *args: {
                "margin_equity_usdt": 200.0,
                "maintenance_margin_usdt": 5.0,
            },
        )
    except ValueError as error:
        assert "同一个模拟账户" in str(error)
    else:
        raise AssertionError("must reject cross-account settlement scheduler")


def test_lifecycle_runtime_reads_clock_after_market_quotes():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    trader.position = position()
    calls = []
    scheduler = FakeSettlementScheduler(trader)

    def fetch_market(symbol):
        calls.append("market")
        return snapshot(spot_time=2_000, perp_time=2_000)

    def read_clock():
        calls.append("clock")
        return 2_001

    runtime = FundingArbitragePositionLifecycleRuntime(
        trader,
        scheduler,
        FundingArbitrageRiskController(trader),
        market_snapshot_fetcher=fetch_market,
        margin_provider=lambda *args: {
            "margin_equity_usdt": 200.0,
            "maintenance_margin_usdt": 5.0,
        },
        clock=read_clock,
    )

    result = runtime.run_once()

    assert result["status"] == "monitored"
    assert calls == ["market", "clock"]

def test_lifecycle_runtime_halts_on_invalid_settlement_result():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    trader.position = position()
    runtime, scheduler = make_runtime(trader)
    scheduler.run_once = lambda: None

    result = runtime.run_once()

    assert result["status"] == "monitored"
    assert result["settlement"]["status"] == "reconciliation_required"
    assert trader.position is not None


def test_lifecycle_runtime_halts_when_settlement_reports_no_position_but_position_remains():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    trader.position = position()
    runtime, scheduler = make_runtime(
        trader, settlement={"status": "no_position"}
    )

    result = runtime.run_once()

    assert result["status"] == "reconciliation_required"
    assert "仍存在持仓" in result["reason"]
    assert trader.position is not None


def test_lifecycle_runtime_can_still_monitor_risk_when_settlement_data_is_unavailable():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    trader.position = position()
    runtime, _ = make_runtime(
        trader,
        settlement={
            "status": "data_unavailable",
            "reason": "public endpoint timeout",
        },
    )

    result = runtime.run_once()

    assert result["status"] == "monitored"
    assert result["settlement"]["status"] == "data_unavailable"
    assert result["risk"]["decision"] == "HOLD"
    assert trader.position is not None


def test_lifecycle_runtime_exits_when_marked_equity_is_negative():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    trader.position = position()
    runtime, _ = make_runtime(
        trader,
        margin={"margin_equity_usdt": -1.0, "maintenance_margin_usdt": 5.0},
    )

    result = runtime.run_once()

    assert result["status"] == "monitored"
    assert result["risk"]["decision"] == "EXIT_REQUIRED"
    assert "保证金权益" in " ".join(result["risk"]["reasons"])
    assert trader.position is None
