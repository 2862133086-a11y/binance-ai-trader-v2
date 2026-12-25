"""资金费率套利纸面执行运行器测试。"""
import time

import pytest

from backend.trading.funding_arbitrage_execution import FundingArbitrageExecutionCoordinator
from backend.trading.funding_arbitrage_paper_trader import FundingArbitragePaperTrader
from backend.trading.funding_arbitrage_account_store import FundingArbitrageAccountStore
from backend.market_data.funding_arbitrage_history_store import FundingArbitrageHistoryStore
from backend.trading.funding_arbitrage_paper_settlement import FundingArbitragePaperSettlementScheduler
from backend.strategy.funding_arbitrage_paper_runtime import (
    FundingArbitragePaperRuntime,
    FundingPaperExecutionConfig,
    load_funding_paper_margin_assumptions,
    build_funding_paper_margin_provider,
)


class FakeResearchRuntime:
    def __init__(self, reports):
        self.reports = reports
        self.status = "success"
        self.calls = 0

    def run_once(self):
        self.calls += 1
        return {
            "status": self.status,
            "mode": "research_only",
            "execution_enabled": False,
            "reports": self.reports,
        }


class FakeSettlementScheduler:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    def run_once(self):
        self.calls += 1
        return self.result


def candidate():
    now = int(time.time() * 1000)
    # 使用与生产准入相同的输出契约构造一个已通过准入的纸面候选。
    return {
        "status": "eligible",
        "decision": "SIMULATED_CANDIDATE",
        "symbol": "BTCUSDT",
        "direction": "spot_long_perpetual_short",
        "spot_notional_usdt": 19.9,
        "perpetual_notional_usdt": 19.9,
        "timestamp_ms": now,
    }


def make_runtime(tmp_path, reports, *, enabled=True):
    store = FundingArbitrageAccountStore(str(tmp_path / "funding-paper.sqlite3"))
    trader = FundingArbitragePaperTrader(
        initial_balance=200,
        fee_rate=0.0002,
        slippage_rate=0.0001,
        max_notional_percent=0.1,
        state_store=store,
    )
    coordinator = FundingArbitrageExecutionCoordinator(trader)
    research = FakeResearchRuntime(reports)
    runtime = FundingArbitragePaperRuntime(
        FundingPaperExecutionConfig(enabled=enabled),
        research_runtime=research,
        coordinator=coordinator,
    )
    return runtime, trader, research, store


def test_paper_runtime_is_disabled_by_default_and_does_not_scan(tmp_path):
    runtime, trader, research, store = make_runtime(
        tmp_path,
        [{"status": "success", "execution_enabled": False, "symbol": "BTCUSDT", "decision": "SIMULATED_CANDIDATE", "candidate": candidate()}],
        enabled=False,
    )
    result = runtime.run_once()
    assert result["status"] == "disabled"
    assert result["live_trading_enabled"] is False
    assert research.calls == 0
    assert trader.position is None
    store.close()


def test_paper_runtime_executes_only_eligible_candidate_with_public_books(tmp_path, monkeypatch):
    from backend.market_data import funding_arbitrage_market_data as market

    now = int(time.time() * 1000)
    book = {
        "timestamp_ms": now,
        "bids": [["99900", "1"]],
        "asks": [["100100", "1"]],
    }
    monkeypatch.setattr(
        market,
        "get_funding_arbitrage_order_books",
        lambda *args, **kwargs: {
            "status": "success",
            "symbol": "BTCUSDT",
            "receive_skew_ms": 5,
            "spot": book,
            "perpetual": book,
        },
    )
    runtime, trader, research, store = make_runtime(
        tmp_path,
        [{"status": "success", "execution_enabled": False, "symbol": "BTCUSDT", "decision": "SIMULATED_CANDIDATE", "candidate": candidate()}],
    )
    result = runtime.run_once()
    assert result["status"] == "opened", result
    assert result["mode"] == "paper_only"
    assert result["live_trading_enabled"] is False
    assert result["attempted"] is True
    assert trader.get_state()["has_open_position"] is True
    assert research.calls == 1
    store.close()


def test_paper_runtime_does_not_scan_or_open_second_position(tmp_path):
    runtime, trader, research, store = make_runtime(
        tmp_path,
        [{"status": "success", "execution_enabled": False, "symbol": "BTCUSDT", "decision": "SIMULATED_CANDIDATE", "candidate": candidate()}],
    )
    trader.position = {"symbol": "BTCUSDT"}
    result = runtime.run_once()
    assert result["status"] == "position_active"
    assert result["attempted"] is False
    assert research.calls == 0
    store.close()


def test_paper_runtime_requires_candidate_to_match_report_symbol(tmp_path):
    bad = candidate()
    bad["symbol"] = "ETHUSDT"
    runtime, trader, research, store = make_runtime(
        tmp_path,
        [{"status": "success", "execution_enabled": False, "symbol": "BTCUSDT", "decision": "SIMULATED_CANDIDATE", "candidate": bad}],
    )
    result = runtime.run_once()
    assert result["status"] == "error"
    assert result["attempted"] is False
    assert trader.position is None
    store.close()


def test_paper_runtime_env_requires_explicit_enable():
    with pytest.raises(RuntimeError, match="默认关闭"):
        FundingPaperExecutionConfig.from_env({})


def test_paper_runtime_rejects_invalid_execution_bounds():
    with pytest.raises(ValueError):
        FundingPaperExecutionConfig(enabled=True, max_book_age_ms=0)
    with pytest.raises(ValueError):
        FundingPaperExecutionConfig(enabled=True, max_slippage_bps=101)

def test_paper_runtime_rejects_partial_research_result_before_execution(tmp_path):
    runtime, trader, research, store = make_runtime(
        tmp_path,
        [{"status": "success", "execution_enabled": False, "symbol": "BTCUSDT",
          "decision": "SIMULATED_CANDIDATE", "candidate": candidate()}],
    )
    research.status = "partial"

    result = runtime.run_once()

    assert result["status"] == "error"
    assert result["attempted"] is False
    assert trader.position is None
    store.close()


def test_paper_runtime_rejects_malformed_account_snapshot(tmp_path):
    runtime, trader, research, store = make_runtime(
        tmp_path,
        [{"status": "success", "execution_enabled": False, "symbol": "BTCUSDT",
          "decision": "SIMULATED_CANDIDATE", "candidate": candidate()}],
    )
    trader.get_state = lambda: {
        "balance": "200",
        "bankrupt": False,
        "has_open_position": False,
    }

    result = runtime.run_once()

    assert result["status"] == "error"
    assert "账户状态" in result["reason"]
    assert research.calls == 0
    store.close()


def test_paper_runtime_ignores_candidate_from_non_success_report(tmp_path):
    runtime, trader, research, store = make_runtime(
        tmp_path,
        [{"status": "hold", "execution_enabled": False, "symbol": "BTCUSDT",
          "decision": "SIMULATED_CANDIDATE", "candidate": candidate()}],
    )

    result = runtime.run_once()

    assert result["status"] == "no_candidate"
    assert result["attempted"] is False
    assert trader.position is None
    store.close()


def test_paper_runtime_config_requires_supported_book_age_and_allows_zero_skew():
    with pytest.raises(ValueError, match="盘口时效"):
        FundingPaperExecutionConfig(enabled=True, max_book_age_ms=99)
    config = FundingPaperExecutionConfig(
        enabled=True,
        max_book_age_ms=100,
        max_receive_skew_ms=0,
    )
    assert config.max_receive_skew_ms == 0

def test_paper_runtime_settles_existing_position_before_reporting_active(tmp_path):
    runtime, trader, research, store = make_runtime(tmp_path, [])
    trader.position = {"symbol": "BTCUSDT"}
    scheduler = FakeSettlementScheduler({
        "status": "settled",
        "count": 1,
        "live_trading_enabled": False,
    })
    runtime.settlement_scheduler = scheduler

    result = runtime.run_once()

    assert result["status"] == "position_active"
    assert result["settlement"]["status"] == "settled"
    assert result["settlement_monitoring_enabled"] is True
    assert scheduler.calls == 1
    assert research.calls == 0
    store.close()


def test_paper_runtime_halts_after_unknown_settlement_and_never_retries(tmp_path):
    runtime, trader, research, store = make_runtime(tmp_path, [])
    trader.position = {"symbol": "BTCUSDT"}
    scheduler = FakeSettlementScheduler({
        "status": "reconciliation_required",
        "reason": "unknown ledger outcome",
    })
    runtime.settlement_scheduler = scheduler

    first = runtime.run_once()
    second = runtime.run_once()

    assert first["status"] == "reconciliation_required"
    assert first["automatic_retry_allowed"] is False
    assert second["status"] == "reconciliation_required"
    assert scheduler.calls == 1
    assert runtime.stop_event.is_set()
    assert research.calls == 0
    store.close()


def test_paper_runtime_retries_data_unavailable_without_opening(tmp_path):
    runtime, trader, research, store = make_runtime(tmp_path, [])
    trader.position = {"symbol": "BTCUSDT"}
    scheduler = FakeSettlementScheduler({
        "status": "data_unavailable",
        "reason": "public settlement endpoint unavailable",
    })
    runtime.settlement_scheduler = scheduler

    first = runtime.run_once()
    second = runtime.run_once()

    assert first["status"] == "data_unavailable"
    assert second["status"] == "data_unavailable"
    assert scheduler.calls == 2
    assert research.calls == 0
    assert not runtime.stop_event.is_set()
    store.close()


def test_paper_runtime_rejects_settlement_position_mismatch(tmp_path):
    runtime, trader, research, store = make_runtime(tmp_path, [])
    trader.position = {"symbol": "BTCUSDT"}
    scheduler = FakeSettlementScheduler({"status": "no_position"})
    runtime.settlement_scheduler = scheduler

    result = runtime.run_once()

    assert result["status"] == "reconciliation_required"
    assert scheduler.calls == 1
    assert runtime.stop_event.is_set()
    assert research.calls == 0
    store.close()


def test_paper_runtime_config_validates_settlement_batch_limit():
    with pytest.raises(ValueError, match="max_settlement_events_per_cycle"):
        FundingPaperExecutionConfig(
            enabled=True, max_settlement_events_per_cycle=51
        )
    config = FundingPaperExecutionConfig(
        enabled=True, max_receive_skew_ms=0,
        max_settlement_events_per_cycle=25,
    )
    assert config.max_settlement_events_per_cycle == 25

def test_paper_runtime_halts_insolvent_account_with_open_position(tmp_path):
    runtime, trader, research, store = make_runtime(tmp_path, [])
    trader.position = {"symbol": "BTCUSDT"}
    trader.balance = 0
    trader.bankrupt = True
    scheduler = FakeSettlementScheduler({"status": "no_new_events"})
    runtime.settlement_scheduler = scheduler

    result = runtime.run_once()

    assert result["status"] == "reconciliation_required"
    assert runtime.stop_event.is_set()
    assert scheduler.calls == 0
    assert research.calls == 0
    store.close()


def test_paper_runtime_halts_if_settlement_exhausts_equity(tmp_path):
    runtime, trader, research, store = make_runtime(tmp_path, [])
    trader.position = {"symbol": "BTCUSDT"}

    class InsolventSettlement:
        def run_once(self):
            trader.balance = 0
            trader.bankrupt = True
            return {"status": "settled", "count": 1}

    runtime.settlement_scheduler = InsolventSettlement()
    result = runtime.run_once()

    assert result["status"] == "reconciliation_required"
    assert runtime.stop_event.is_set()
    assert research.calls == 0
    store.close()


def test_paper_runtime_reads_settlement_batch_limit_from_env():
    config = FundingPaperExecutionConfig.from_env({
        "FUNDING_PAPER_EXECUTION_ENABLED": "true",
        "FUNDING_PAPER_SETTLEMENT_MAX_EVENTS_PER_CYCLE": "12",
    })
    assert config.max_settlement_events_per_cycle == 12

def test_paper_runtime_integrates_idempotent_actual_funding_settlement(tmp_path):
    account_store = FundingArbitrageAccountStore(
        str(tmp_path / "integrated-paper-account.sqlite3")
    )
    history_store = FundingArbitrageHistoryStore(
        str(tmp_path / "integrated-funding-history.sqlite3")
    )
    trader = FundingArbitragePaperTrader(
        initial_balance=200,
        fee_rate=0.0002,
        slippage_rate=0.0001,
        max_notional_percent=0.1,
        state_store=account_store,
        account_key="integrated-funding-paper",
    )
    opened = trader.open_position(
        candidate(),
        timestamp_ms=1_000,
        spot_reference_price=100.0,
        perpetual_reference_price=101.0,
    )
    assert opened["status"] == "opened"

    funding_event = {
        "timestamp_ms": 120_000,
        "funding_rate": 0.0001,
        "mark_price": 101.0,
        "spot_price": 100.0,
        "spot_price_timestamp_ms": 60_000,
        "spot_price_source": "previous_closed_1m",
    }
    calls = []

    def fetch_events(symbol, **kwargs):
        calls.append(kwargs["start_time_ms"])
        events = [funding_event] if kwargs["start_time_ms"] <= 120_000 else []
        return {"status": "success", "symbol": symbol, "data": events}

    scheduler = FundingArbitragePaperSettlementScheduler(
        trader,
        history_store,
        event_fetcher=fetch_events,
        clock=lambda: 180_000,
    )
    research = FakeResearchRuntime([])
    runtime = FundingArbitragePaperRuntime(
        FundingPaperExecutionConfig(enabled=True),
        research_runtime=research,
        coordinator=FundingArbitrageExecutionCoordinator(trader),
        settlement_scheduler=scheduler,
    )

    first = runtime.run_once()
    balance_after_settlement = trader.balance
    second = runtime.run_once()

    assert first["status"] == "position_active"
    assert first["settlement"]["status"] == "settled"
    assert first["settlement"]["count"] == 1
    assert first["account"]["position"]["last_accounting_timestamp_ms"] == 120_000
    assert second["status"] == "position_active"
    assert second["settlement"]["status"] == "no_new_events"
    assert trader.balance == balance_after_settlement
    assert calls == [1_001, 120_001]
    assert research.calls == 0

    history_store.close()
    account_store.close()

def test_paper_runtime_stops_on_bankrupt_account_without_position(tmp_path):
    runtime, trader, research, store = make_runtime(tmp_path, [])
    trader.balance = 0
    trader.bankrupt = True

    result = runtime.run_once()

    assert result["status"] == "blocked"
    assert runtime.stop_event.is_set()
    assert research.calls == 0
    store.close()

def test_funding_paper_runtime_caps_single_leg_notional_to_ten_percent_by_default():
    config = FundingPaperExecutionConfig(enabled=True)
    assert config.max_notional_percent == 0.10


def test_funding_paper_runtime_rejects_excessive_single_leg_notional_cap():
    with pytest.raises(ValueError, match="max_notional_percent"):
        FundingPaperExecutionConfig(
            enabled=True,
            max_notional_percent=0.5,
        )


def test_funding_paper_runtime_validates_research_notional_against_account_cap():
    from backend.strategy.funding_arbitrage_paper_runtime import (
        _validate_research_notional,
    )

    assert _validate_research_notional(
        19.9, initial_balance=200, max_notional_percent=0.10,
        max_slippage_bps=25,
    ) == 19.9
    with pytest.raises(ValueError, match="单腿仓位上限"):
        _validate_research_notional(
            20, initial_balance=200, max_notional_percent=0.10,
            max_slippage_bps=25,
        )


def test_funding_paper_runtime_reads_conservative_notional_cap_from_env():
    config = FundingPaperExecutionConfig.from_env({
        "FUNDING_PAPER_EXECUTION_ENABLED": "true",
        "FUNDING_PAPER_MAX_NOTIONAL_PERCENT": "0.10",
    })
    assert config.max_notional_percent == 0.10

def test_funding_paper_runtime_rejects_trader_cap_above_runtime_limit(tmp_path):
    account_store = FundingArbitrageAccountStore(
        str(tmp_path / "excessive-paper-account.sqlite3")
    )
    trader = FundingArbitragePaperTrader(
        initial_balance=200,
        max_notional_percent=0.2,
        state_store=account_store,
    )
    research = FakeResearchRuntime([])
    with pytest.raises(ValueError, match="风险上限"):
        FundingArbitragePaperRuntime(
            FundingPaperExecutionConfig(enabled=True, max_notional_percent=0.1),
            research_runtime=research,
            coordinator=FundingArbitrageExecutionCoordinator(trader),
        )
    account_store.close()


def test_paper_runtime_rejects_settlement_scheduler_bound_to_another_account(tmp_path):
    runtime, trader, research, store = make_runtime(tmp_path, [])
    other = FundingArbitragePaperTrader(initial_balance=200)
    scheduler = FakeSettlementScheduler({"status": "no_new_events"})
    scheduler.paper_trader = other

    with pytest.raises(ValueError, match="同一个资金费率模拟账户"):
        FundingArbitragePaperRuntime(
            runtime.config,
            research_runtime=research,
            coordinator=FundingArbitrageExecutionCoordinator(trader),
            settlement_scheduler=scheduler,
        )

    store.close()

def test_paper_margin_provider_uses_marked_equity_and_explicit_margin_model():
    assumptions = {
        "spot_collateral_rate": 1.0,
        "perpetual_initial_margin_rate": 0.05,
        "perpetual_maintenance_margin_rate": 0.025,
        "additional_buffer_rate": 0.10,
        "minimum_maintenance_coverage": 1.5,
    }
    provider = build_funding_paper_margin_provider(
        assumptions, max_loss_usdt=1.0
    )
    position = {
        "spot_side": "long",
        "perpetual_side": "short",
        "spot_quantity": 0.1,
        "perpetual_quantity": 0.1,
        "spot_entry_price": 100.0,
        "perpetual_entry_price": 101.0,
    }
    margin = provider(
        position,
        {"balance": 200.0},
        {"spot_price": 99.0, "perpetual_mark_price": 102.0},
    )

    assert margin["margin_equity_usdt"] == pytest.approx(199.8)
    assert margin["maintenance_margin_usdt"] == pytest.approx(0.255)
    assert margin["max_loss_usdt"] == 1.0
    assert margin["max_basis_deviation_rate"] == 0.01
    assert margin["margin_assumptions"] == assumptions
    assert margin["spot_borrow_available"] is False


def test_paper_margin_provider_fails_closed_on_invalid_position_fields():
    assumptions = {
        "spot_collateral_rate": 1.0,
        "perpetual_initial_margin_rate": 0.05,
        "perpetual_maintenance_margin_rate": 0.025,
        "additional_buffer_rate": 0.10,
        "minimum_maintenance_coverage": 1.5,
    }
    provider = build_funding_paper_margin_provider(
        assumptions, max_loss_usdt=1.0
    )

    with pytest.raises(ValueError, match="方向无效"):
        provider(
            {
                "spot_side": "unknown",
                "perpetual_side": "short",
                "spot_quantity": 0.1,
                "perpetual_quantity": 0.1,
                "spot_entry_price": 100.0,
                "perpetual_entry_price": 101.0,
            },
            {"balance": 200.0},
            {"spot_price": 100.0, "perpetual_mark_price": 101.0},
        )


def test_paper_margin_provider_preserves_negative_marked_equity():
    assumptions = {
        "spot_collateral_rate": 1.0,
        "perpetual_initial_margin_rate": 0.05,
        "perpetual_maintenance_margin_rate": 0.025,
        "additional_buffer_rate": 0.10,
        "minimum_maintenance_coverage": 1.5,
    }
    provider = build_funding_paper_margin_provider(
        assumptions, max_loss_usdt=1.0
    )
    position = {
        "spot_side": "long",
        "perpetual_side": "short",
        "spot_quantity": 0.1,
        "perpetual_quantity": 0.1,
        "spot_entry_price": 100.0,
        "perpetual_entry_price": 101.0,
    }
    margin = provider(
        position,
        {"balance": 1.0},
        {"spot_price": 1.0, "perpetual_mark_price": 200.0},
    )
    assert margin["margin_equity_usdt"] < 0
    assert margin["maintenance_margin_usdt"] > 0
    assert "margin_assumptions" not in margin


def test_margin_assumptions_are_required_and_validated():
    with pytest.raises(RuntimeError, match="必须明确配置保证金假设"):
        load_funding_paper_margin_assumptions({})
    assumptions = load_funding_paper_margin_assumptions({
        "FUNDING_PAPER_SPOT_COLLATERAL_RATE": "1.0",
        "FUNDING_PAPER_PERPETUAL_INITIAL_MARGIN_RATE": "0.05",
        "FUNDING_PAPER_PERPETUAL_MAINTENANCE_MARGIN_RATE": "0.025",
    })
    assert assumptions["spot_collateral_rate"] == 1.0
    assert assumptions["perpetual_initial_margin_rate"] == 0.05


def test_margin_assumptions_reject_maintenance_above_initial():
    with pytest.raises(ValueError, match="假设无效"):
        load_funding_paper_margin_assumptions({
            "FUNDING_PAPER_SPOT_COLLATERAL_RATE": "1.0",
            "FUNDING_PAPER_PERPETUAL_INITIAL_MARGIN_RATE": "0.02",
            "FUNDING_PAPER_PERPETUAL_MAINTENANCE_MARGIN_RATE": "0.03",
        })


def test_funding_paper_runtime_config_loads_max_loss():
    config = FundingPaperExecutionConfig.from_env({
        "FUNDING_PAPER_EXECUTION_ENABLED": "true",
        "FUNDING_PAPER_MAX_LOSS_USDT": "2.5",
    })
    assert config.max_loss_usdt == 2.5
    with pytest.raises(ValueError, match="max_loss_usdt"):
        FundingPaperExecutionConfig(enabled=True, max_loss_usdt=0)

def test_funding_paper_runtime_reads_position_poll_and_reentry_cooldown():
    config = FundingPaperExecutionConfig.from_env({
        "FUNDING_PAPER_EXECUTION_ENABLED": "true",
        "FUNDING_PAPER_POSITION_POLL_SECONDS": "7",
        "FUNDING_PAPER_REENTRY_COOLDOWN_SECONDS": "900",
    })
    assert config.position_poll_interval_seconds == 7
    assert config.reentry_cooldown_seconds == 900


def test_funding_paper_runtime_rejects_invalid_position_poll_and_cooldown():
    with pytest.raises(ValueError):
        FundingPaperExecutionConfig(
            enabled=True, position_poll_interval_seconds=0
        )
    with pytest.raises(ValueError):
        FundingPaperExecutionConfig(
            enabled=True, reentry_cooldown_seconds=86_401
        )

def test_paper_runtime_skips_candidate_above_dynamic_equity_based_leg_cap(tmp_path):
    runtime, trader, research, store = make_runtime(
        tmp_path,
        [{
            "status": "success",
            "execution_enabled": False,
            "symbol": "BTCUSDT",
            "decision": "SIMULATED_CANDIDATE",
            "candidate": candidate(),
        }],
    )
    trader.balance = 190.0
    runtime.coordinator.execute_from_public_order_books = lambda *args, **kwargs: (
        pytest.fail("over-cap candidate must not reach the execution coordinator")
    )

    result = runtime.run_once()

    assert result["status"] == "no_candidate"
    assert result["attempted"] is False
    assert result["max_leg_notional_usdt"] < 19.9
    assert trader.position is None
    store.close()


def test_margin_provider_leaves_unborrowable_spot_short_for_risk_exit():
    assumptions = {
        "spot_collateral_rate": 1.0,
        "perpetual_initial_margin_rate": 0.05,
        "perpetual_maintenance_margin_rate": 0.025,
        "additional_buffer_rate": 0.10,
        "minimum_maintenance_coverage": 1.5,
    }
    provider = build_funding_paper_margin_provider(
        assumptions, max_loss_usdt=1.0
    )
    position = {
        "spot_side": "short",
        "perpetual_side": "long",
        "spot_quantity": 0.1,
        "perpetual_quantity": 0.1,
        "spot_entry_price": 100.0,
        "perpetual_entry_price": 101.0,
    }
    context = provider(
        position,
        {"balance": 200.0},
        {"spot_price": 100.0, "perpetual_mark_price": 101.0},
    )

    assert context["spot_borrow_available"] is False
    assert "margin_assumptions" not in context
    assert context["margin_equity_usdt"] == pytest.approx(200.0)


def test_production_arbitrage_runtime_refuses_legacy_isolated_account():
    from backend.strategy.funding_arbitrage_paper_runtime import (
        UnifiedLedgerExecutionNotIntegrated,
        require_unified_arbitrage_execution,
    )

    with pytest.raises(UnifiedLedgerExecutionNotIntegrated, match="独立模拟账户"):
        require_unified_arbitrage_execution()


def test_production_main_blocks_before_initializing_legacy_accounts(monkeypatch, capsys):
    from backend.strategy.funding_arbitrage_paper_runtime import main

    monkeypatch.setenv("FUNDING_PAPER_EXECUTION_ENABLED", "true")
    assert main() == 2
    output = capsys.readouterr().out
    assert '"status": "blocked"' in output
    assert "统一账本尚未接管" in output
