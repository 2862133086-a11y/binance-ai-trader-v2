"""资金费率套利纸面执行运行器测试。"""
import time

import pytest

from backend.strategy.funding_arbitrage_service import evaluate_funding_arbitrage_symbol
from backend.trading.funding_arbitrage_execution import FundingArbitrageExecutionCoordinator
from backend.trading.funding_arbitrage_paper_trader import FundingArbitragePaperTrader
from backend.trading.funding_arbitrage_account_store import FundingArbitrageAccountStore
from backend.strategy.funding_arbitrage_paper_runtime import (
    FundingArbitragePaperRuntime,
    FundingPaperExecutionConfig,
)


class FakeResearchRuntime:
    def __init__(self, reports):
        self.reports = reports
        self.calls = 0

    def run_once(self):
        self.calls += 1
        return {
            "status": "success",
            "mode": "research_only",
            "execution_enabled": False,
            "reports": self.reports,
        }


def candidate():
    now = int(time.time() * 1000)
    result = evaluate_funding_arbitrage_symbol
    # 使用与生产准入相同的输出契约构造一个已通过准入的纸面候选。
    return {
        "status": "eligible",
        "decision": "SIMULATED_CANDIDATE",
        "symbol": "BTCUSDT",
        "direction": "spot_long_perpetual_short",
        "spot_notional_usdt": 80.0,
        "perpetual_notional_usdt": 80.0,
        "timestamp_ms": now,
    }


def make_runtime(tmp_path, reports, *, enabled=True):
    store = FundingArbitrageAccountStore(str(tmp_path / "funding-paper.sqlite3"))
    trader = FundingArbitragePaperTrader(
        initial_balance=200,
        fee_rate=0.0002,
        slippage_rate=0.0001,
        max_notional_percent=0.5,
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
        [{"symbol": "BTCUSDT", "decision": "SIMULATED_CANDIDATE", "candidate": candidate()}],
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
        [{"symbol": "BTCUSDT", "decision": "SIMULATED_CANDIDATE", "candidate": candidate()}],
    )
    result = runtime.run_once()
    assert result["status"] == "opened"
    assert result["mode"] == "paper_only"
    assert result["live_trading_enabled"] is False
    assert result["attempted"] is True
    assert trader.get_state()["has_open_position"] is True
    assert research.calls == 1
    store.close()


def test_paper_runtime_does_not_scan_or_open_second_position(tmp_path):
    runtime, trader, research, store = make_runtime(
        tmp_path,
        [{"symbol": "BTCUSDT", "decision": "SIMULATED_CANDIDATE", "candidate": candidate()}],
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
        [{"symbol": "BTCUSDT", "decision": "SIMULATED_CANDIDATE", "candidate": bad}],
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
