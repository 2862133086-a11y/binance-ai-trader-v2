from backend.strategy.funding_rate_arbitrage import evaluate_funding_arbitrage
from backend.trading.funding_arbitrage_paper_trader import FundingArbitragePaperTrader
from backend.trading.funding_arbitrage_risk_controller import FundingArbitrageRiskController


def make_trader():
    trader = FundingArbitragePaperTrader(
        initial_balance=200,
        fee_rate=0.0002,
        slippage_rate=0.0001,
        max_notional_percent=0.5,
    )
    candidate = evaluate_funding_arbitrage(
        symbol="BTCUSDT",
        spot_price=100_000,
        perpetual_mark_price=100_010,
        predicted_funding_rate=0.001,
        funding_interval_hours=8,
        next_funding_time_ms=3_601_000,
        data_timestamp_ms=1_000,
        now_ms=1_000,
        holding_period_hours=8,
        notional_usdt=80,
        fee_rate=0.00002,
        slippage_rate=0.00001,
        basis_risk_buffer_rate=0.00001,
    )
    opened = trader.open_position(
        candidate,
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_010,
    )
    assert opened["status"] == "opened"
    return trader


def monitor(controller, **overrides):
    args = {
        "spot_price": 100_000,
        "perpetual_price": 100_010,
        "timestamp_ms": 2_000,
        "spot_data_timestamp_ms": 2_000,
        "perpetual_data_timestamp_ms": 2_000,
        "margin_equity_usdt": 20,
        "maintenance_margin_usdt": 5,
    }
    args.update(overrides)
    return controller.monitor(**args)



def make_borrowed_short_trader():
    trader = FundingArbitragePaperTrader(
        initial_balance=200,
        fee_rate=0.0002,
        slippage_rate=0.0001,
        max_notional_percent=0.5,
        spot_borrow_available=True,
        spot_borrow_rate_per_hour=0.00001,
    )
    candidate = evaluate_funding_arbitrage(
        symbol="BTCUSDT",
        spot_price=100_000,
        perpetual_mark_price=100_010,
        predicted_funding_rate=-0.001,
        funding_interval_hours=8,
        next_funding_time_ms=3_601_000,
        data_timestamp_ms=1_000,
        now_ms=1_000,
        holding_period_hours=8,
        notional_usdt=80,
        fee_rate=0.00002,
        slippage_rate=0.00001,
        basis_risk_buffer_rate=0.00001,
        spot_borrow_available=True,
        spot_borrow_rate_per_hour=0.00001,
    )
    opened = trader.open_position(
        candidate,
        timestamp_ms=1_000,
        spot_reference_price=100_000,
        perpetual_reference_price=100_010,
    )
    assert opened["status"] == "opened"
    return trader


def test_borrow_unavailable_signal_forces_guarded_paper_exit():
    trader = make_borrowed_short_trader()
    result = monitor(
        FundingArbitrageRiskController(trader),
        spot_borrow_available=False,
    )

    assert result["status"] == "exited"
    assert result["decision"] == "EXIT_REQUIRED"
    assert "现货借币不可用或收到召回通知" in result["reasons"]
    assert result["close_result"]["close_reason"] == "spot_borrow_recall"
    assert trader.position is None


def test_borrow_recall_with_stale_market_data_pauses_without_using_old_quotes():
    trader = make_borrowed_short_trader()
    result = monitor(
        FundingArbitrageRiskController(trader),
        spot_borrow_available=False,
        spot_data_timestamp_ms=0,
    )

    assert result["decision"] == "PAUSE_AND_REFRESH"
    assert result["action"] == "pause_borrow_recall_exit_until_fresh_quotes"
    assert trader.position is not None


def test_borrow_availability_signal_must_be_boolean_or_none():
    trader = make_borrowed_short_trader()
    result = monitor(
        FundingArbitrageRiskController(trader),
        spot_borrow_available="false",
    )

    assert result["status"] == "invalid"
    assert result["decision"] == "PAUSE_AND_REFRESH"
    assert trader.position is not None


def test_healthy_position_is_monitored_without_closing():
    trader = make_trader()
    result = monitor(FundingArbitrageRiskController(trader))

    assert result["decision"] == "HOLD"
    assert result["action"] == "none"
    assert trader.position is not None


def test_basis_risk_trigger_closes_both_paper_legs():
    trader = make_trader()
    result = monitor(
        FundingArbitrageRiskController(trader),
        perpetual_price=102_000,
    )

    assert result["status"] == "exited"
    assert result["decision"] == "EXIT_REQUIRED"
    assert result["action"] == "paper_position_closed"
    assert trader.position is None
    assert len(trader.history) == 1


def test_stale_market_data_pauses_without_closing_position():
    trader = make_trader()
    result = monitor(
        FundingArbitrageRiskController(trader),
        perpetual_price=102_000,
        perpetual_data_timestamp_ms=0,
    )

    assert result["decision"] == "PAUSE_AND_REFRESH"
    assert result["action"] == "none"
    assert trader.position is not None


def test_exit_trigger_with_non_increasing_timestamp_does_not_mutate_position():
    trader = make_trader()
    result = monitor(
        FundingArbitrageRiskController(trader),
        timestamp_ms=1_000,
        spot_data_timestamp_ms=1_000,
        perpetual_data_timestamp_ms=1_000,
        perpetual_price=102_000,
    )

    assert result["status"] == "exit_failed"
    assert trader.position is not None


def test_controller_handles_no_open_position():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    result = monitor(FundingArbitrageRiskController(trader))

    assert result["status"] == "no_position"
    assert result["decision"] == "HOLD"



def valid_margin_assumptions():
    return {
        "spot_collateral_rate": 1.0,
        "perpetual_initial_margin_rate": 0.10,
        "perpetual_maintenance_margin_rate": 0.005,
        "additional_buffer_rate": 0.10,
        "minimum_maintenance_coverage": 1.5,
    }


def test_margin_assumptions_with_sufficient_equity_keep_position_open():
    trader = make_trader()
    result = monitor(
        FundingArbitrageRiskController(trader),
        margin_equity_usdt=200,
        margin_assumptions=valid_margin_assumptions(),
    )

    assert result["decision"] == "HOLD"
    assert result["margin_estimate"]["decision"] == "MARGIN_OK"
    assert result["action"] == "none"
    assert trader.position is not None


def test_margin_assumptions_with_insufficient_equity_require_paper_exit():
    trader = make_trader()
    result = monitor(
        FundingArbitrageRiskController(trader),
        margin_equity_usdt=20,
        margin_assumptions=valid_margin_assumptions(),
    )

    assert result["decision"] == "EXIT_REQUIRED"
    assert result["margin_estimate"]["decision"] == "INSUFFICIENT_INITIAL_MARGIN"
    assert result["status"] == "exited"
    assert result["action"] == "paper_position_closed"
    assert trader.position is None


def test_margin_assumptions_reject_missing_or_unknown_fields_without_mutation():
    trader = make_trader()
    assumptions = valid_margin_assumptions()
    assumptions["unverified_exchange_rule"] = 0.2
    result = monitor(
        FundingArbitrageRiskController(trader),
        margin_assumptions=assumptions,
    )

    assert result["status"] == "invalid"
    assert result["decision"] == "PAUSE_AND_REFRESH"
    assert trader.position is not None

def test_insolvent_paper_account_forces_exit_with_fresh_quotes():
    trader = make_trader()
    trader.balance = 0.0
    trader.bankrupt = True

    result = monitor(FundingArbitrageRiskController(trader))

    assert result["status"] == "exited"
    assert result["decision"] == "EXIT_REQUIRED"
    assert result["action"] == "paper_position_closed"
    assert result["close_result"]["close_reason"] == "paper_account_insolvent_emergency_exit"
    assert trader.position is None


def test_insolvent_paper_account_does_not_use_stale_quotes_for_exit():
    trader = make_trader()
    trader.balance = 0.0
    trader.bankrupt = True

    result = monitor(
        FundingArbitrageRiskController(trader),
        spot_data_timestamp_ms=0,
    )

    assert result["status"] == "invalid"
    assert result["decision"] == "PAUSE_AND_REFRESH"
    assert trader.position is not None


def test_insolvent_paper_account_reports_failed_close_for_manual_reconciliation():
    trader = make_trader()
    trader.balance = 0.0
    trader.bankrupt = True
    trader.close_position = lambda **kwargs: {
        "status": "rejected",
        "reason": "simulated close failure",
    }

    result = monitor(FundingArbitrageRiskController(trader))

    assert result["status"] == "exit_failed"
    assert result["decision"] == "EXIT_REQUIRED"
    assert trader.position is not None


def test_risk_controller_rejects_malformed_paper_account_balance():
    trader = make_trader()
    trader.balance = "200"

    result = monitor(FundingArbitrageRiskController(trader))

    assert result["status"] == "invalid"
    assert result["decision"] == "PAUSE_AND_REFRESH"
    assert trader.position is not None
