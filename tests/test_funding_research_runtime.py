"""资金费率套利研究运行器测试。"""

import pytest

from backend.market_data.archive_activity_guard import retention_guard

from backend.market_data.funding_arbitrage_history_store import (
    FundingArbitrageHistoryStore,
)
from backend.strategy.funding_research_runtime import (
    FundingResearchConfig,
    FundingResearchRuntime,
)


def make_history(now_ms):
    events = []
    for index in range(5, 0, -1):
        timestamp = now_ms - index * 8 * 3_600_000
        events.append({
            "timestamp_ms": timestamp,
            "funding_rate": 0.001 + index * 0.00001,
            "mark_price": 100.0,
            "spot_price": 99.9,
            "spot_price_timestamp_ms": timestamp - 1000,
            "spot_price_source": "test_spot_close",
        })
    return events


def test_funding_research_runtime_persists_forecast_and_opportunity(tmp_path):
    now_ms = 1_800_000_000_000
    config = FundingResearchConfig(
        symbols=("BTCUSDT",),
        database_path=str(tmp_path / "funding.sqlite3"),
    )
    store = FundingArbitrageHistoryStore(config.database_path)
    store.record_settlement_events("BTCUSDT", make_history(now_ms))
    snapshot = {
        "status": "success",
        "symbol": "BTCUSDT",
        "timestamp_ms": now_ms,
        "spot_price": 100,
        "perpetual_mark_price": 100.1,
        "next_funding_time_ms": now_ms + 8 * 3_600_000,
        "funding_interval_hours": 8,
        "funding_interval_source": "exchange_default_8h",
        "observed_last_funding_rate": 0.001,
        "spot_perpetual_basis_rate": 0.001,
    }
    calls = []

    def evaluator(symbol, **kwargs):
        calls.append((symbol, kwargs["forecast"]["predicted_funding_rate"]))
        return {
            "status": "eligible",
            "decision": "SIMULATED_CANDIDATE",
            "reason": "net expected funding positive",
            "mode": "research_only",
        }

    runtime = FundingResearchRuntime(
        config,
        history_store=store,
        snapshot_fetcher=lambda symbol: snapshot,
        evaluator=evaluator,
        clock=lambda: now_ms,
    )
    result = runtime.run_once()
    assert result["status"] == "success"
    assert result["eligible_candidates"] == 1
    assert calls and calls[0][0] == "BTCUSDT"
    assert result["reports"][0]["candidate"]["decision"] == "SIMULATED_CANDIDATE"
    stored = store.load_opportunity_snapshots(
        "BTCUSDT", start_time_ms=now_ms, end_time_ms=now_ms,
    )
    assert len(stored) == 1
    assert stored[0]["payload"]["execution_enabled"] is False
    assert store.load_forecast_snapshots(
        "BTCUSDT",
        start_time_ms=now_ms,
        end_time_ms=now_ms,
    )


def test_funding_research_runtime_holds_without_history_and_never_executes(tmp_path):
    now_ms = 1_800_000_000_000
    config = FundingResearchConfig(
        symbols=("ETHUSDT",),
        database_path=str(tmp_path / "funding.sqlite3"),
    )
    store = FundingArbitrageHistoryStore(config.database_path)
    evaluator_calls = []
    runtime = FundingResearchRuntime(
        config,
        history_store=store,
        snapshot_fetcher=lambda symbol: {
            "status": "success",
            "symbol": symbol,
            "timestamp_ms": now_ms,
            "next_funding_time_ms": now_ms + 8 * 3_600_000,
            "funding_interval_hours": 8,
        },
        evaluator=lambda *args, **kwargs: evaluator_calls.append(args),
        clock=lambda: now_ms,
    )
    result = runtime.run_once()
    assert result["execution_enabled"] is False
    assert result["eligible_candidates"] == 0
    assert evaluator_calls == []
    assert result["reports"][0]["decision"] == "HOLD"


def test_funding_research_config_requires_explicit_enable_and_valid_symbols():
    import pytest

    with pytest.raises(RuntimeError, match="默认关闭"):
        FundingResearchConfig.from_env({})
    with pytest.raises(ValueError, match="symbols"):
        FundingResearchConfig(symbols=(), database_path="data/test.sqlite3")

    shared = FundingResearchConfig.from_env({
        "FUNDING_RESEARCH_ENABLED": "true",
        "FUNDING_RESEARCH_SYMBOLS": "BTCUSDT",
        "FUNDING_RESEARCH_SHARED_GROUP_ACCESS": "true",
    })
    assert shared.shared_group_access is True


def test_funding_research_runtime_rejects_stale_or_wrong_symbol_snapshot(tmp_path):
    now_ms = 1_800_000_000_000
    config = FundingResearchConfig(
        symbols=("BTCUSDT",),
        database_path=str(tmp_path / "funding.sqlite3"),
    )
    store = FundingArbitrageHistoryStore(config.database_path)
    evaluator_calls = []
    runtime = FundingResearchRuntime(
        config,
        history_store=store,
        snapshot_fetcher=lambda symbol: {
            "status": "success",
            "symbol": "ETHUSDT",
            "timestamp_ms": now_ms - 10_000,
            "next_funding_time_ms": now_ms + 8 * 3_600_000,
            "funding_interval_hours": 8,
        },
        evaluator=lambda *args, **kwargs: evaluator_calls.append(args),
        clock=lambda: now_ms,
    )
    result = runtime.run_once()
    assert result["reports"][0]["decision"] == "HOLD"
    assert evaluator_calls == []
    assert store.load_all_opportunity_snapshots(
        start_time_ms=now_ms - 1000, end_time_ms=now_ms,
    ) == []



def test_funding_research_runtime_holds_activity_lease_during_history_reads(tmp_path, monkeypatch):
    import backend.strategy.funding_research_runtime as runtime_module

    now_ms = 1_800_000_000_000
    coordination_db = str(tmp_path / "archive-activity.sqlite3")
    monkeypatch.setattr(
        runtime_module,
        "DEFAULT_ACTIVITY_LOCK_DATABASE",
        coordination_db,
    )
    config = FundingResearchConfig(
        symbols=("BTCUSDT",),
        database_path=str(tmp_path / "funding.sqlite3"),
    )
    store = FundingArbitrageHistoryStore(config.database_path)
    store.record_settlement_events("BTCUSDT", make_history(now_ms))
    original = store.load_settlement_events
    blocked = []

    def guarded(*args, **kwargs):
        with pytest.raises(RuntimeError, match="活动回测/研究任务"):
            with retention_guard(coordination_db):
                pass
        blocked.append(True)
        return original(*args, **kwargs)

    store.load_settlement_events = guarded
    runtime = FundingResearchRuntime(
        config,
        history_store=store,
        snapshot_fetcher=lambda symbol: {
            "status": "success",
            "symbol": symbol,
            "timestamp_ms": now_ms,
            "next_funding_time_ms": now_ms + 8 * 3_600_000,
            "funding_interval_hours": 8,
        },
        evaluator=lambda *args, **kwargs: {
            "status": "hold",
            "decision": "HOLD",
            "reason": "test",
        },
        clock=lambda: now_ms,
    )
    result = runtime.run_once()
    assert result["status"] == "success"
    assert blocked == [True]
