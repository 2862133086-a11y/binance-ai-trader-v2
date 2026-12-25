import pytest

from backend.market_data.archive_activity_guard import retention_guard

from backend.backtest.funding_rate_forecast_metrics import (
    evaluate_funding_forecast_accuracy,
    evaluate_stored_funding_forecast_accuracy,
)
from backend.market_data.funding_arbitrage_history_store import (
    FundingArbitrageHistoryStore,
)


def test_forecast_accuracy_scores_each_snapshot_and_groups_by_source():
    target_one = 1_700_000_000_000
    target_two = target_one + 8 * 3_600_000
    forecasts = [
        {
            "symbol": "BTCUSDT",
            "target_funding_time_ms": target_one,
            "forecast_timestamp_ms": target_one - 3_600_000,
            "predicted_funding_rate": 0.001,
            "source": "model-a",
        },
        {
            "symbol": "BTCUSDT",
            "target_funding_time_ms": target_one,
            "forecast_timestamp_ms": target_one - 1_800_000,
            "predicted_funding_rate": 0.002,
            "source": "model-a",
        },
        {
            "symbol": "BTCUSDT",
            "target_funding_time_ms": target_two,
            "forecast_timestamp_ms": target_two - 3_600_000,
            "predicted_funding_rate": -0.001,
            "source": "model-b",
        },
    ]
    actuals = [
        {"symbol": "BTCUSDT", "timestamp_ms": target_one, "funding_rate": 0.0015},
        {"symbol": "BTCUSDT", "timestamp_ms": target_two, "funding_rate": -0.0005},
        {"symbol": "BTCUSDT", "timestamp_ms": target_two + 8 * 3_600_000, "funding_rate": 0.0},
    ]

    result = evaluate_funding_forecast_accuracy(forecasts, actuals)

    assert result["status"] == "success"
    assert result["metrics"]["forecast_snapshot_count"] == 3
    assert result["metrics"]["unique_target_count"] == 2
    assert result["metrics"]["mae"] == pytest.approx(0.0005)
    assert result["metrics"]["direction_accuracy_percent"] == 100
    assert result["by_source"]["model-a"]["sample_count"] == 2
    assert result["by_source"]["model-b"]["sample_count"] == 1
    assert result["unmatched_actual_count"] == 1


def test_forecast_accuracy_rejects_future_forecast_snapshot():
    target = 1_700_000_000_000
    forecasts = [{
        "target_funding_time_ms": target,
        "forecast_timestamp_ms": target,
        "predicted_funding_rate": 0.001,
        "source": "model",
    }]
    actuals = [{"timestamp_ms": target, "funding_rate": 0.001}]

    result = evaluate_funding_forecast_accuracy(forecasts, actuals)
    assert result["status"] == "error"
    assert "无效" in result["reason"]


def test_forecast_accuracy_rejects_mixed_symbols_and_duplicate_actuals():
    target = 1_700_000_000_000
    forecasts = [{
        "symbol": "BTCUSDT",
        "target_funding_time_ms": target,
        "forecast_timestamp_ms": target - 1,
        "predicted_funding_rate": 0.001,
        "source": "model",
    }]
    mixed_actuals = [{
        "symbol": "ETHUSDT",
        "timestamp_ms": target,
        "funding_rate": 0.001,
    }]
    assert evaluate_funding_forecast_accuracy(forecasts, mixed_actuals)["status"] == "error"

    duplicate_actuals = [
        {"timestamp_ms": target, "funding_rate": 0.001},
        {"timestamp_ms": target, "funding_rate": 0.001},
    ]
    assert evaluate_funding_forecast_accuracy(forecasts, duplicate_actuals)["status"] == "error"


def test_forecast_accuracy_returns_insufficient_when_no_target_matches():
    forecasts = [{
        "target_funding_time_ms": 2_000,
        "forecast_timestamp_ms": 1_000,
        "predicted_funding_rate": 0.001,
        "source": "model",
    }]
    actuals = [{"timestamp_ms": 3_000, "funding_rate": 0.001}]

    result = evaluate_funding_forecast_accuracy(forecasts, actuals)
    assert result["status"] == "insufficient_data"
    assert result["metrics"]["sample_count"] == 0
    assert result["unmatched_forecast_count"] == 1
    assert result["unmatched_actual_count"] == 1

def test_stored_forecast_accuracy_loads_only_matching_target_window():
    store = FundingArbitrageHistoryStore(":memory:")
    target = 1_700_000_000_000
    try:
        store.record_forecast_snapshot(
            symbol="BTCUSDT",
            forecast_timestamp_ms=target - 3_600_000,
            target_funding_time_ms=target,
            predicted_funding_rate=0.001,
            source="ewma_baseline_v1",
        )
        store.record_settlement_events(
            "BTCUSDT",
            [{
                "timestamp_ms": target,
                "funding_rate": 0.0015,
                "mark_price": 100_000,
                "spot_price": 100_000,
                "spot_price_timestamp_ms": target - 1,
                "spot_price_source": "previous_closed_1m",
            }],
        )
        result = evaluate_stored_funding_forecast_accuracy(
            store,
            "BTCUSDT",
            start_time_ms=target,
            end_time_ms=target,
        )
        assert result["status"] == "success"
        assert result["metrics"]["mae"] == pytest.approx(0.0005)
        assert result["matched_events"][0]["source"] == "ewma_baseline_v1"
    finally:
        store.close()




def test_stored_forecast_accuracy_holds_activity_lease_during_reads(tmp_path):
    store = FundingArbitrageHistoryStore(":memory:")
    target = 1_700_000_000_000
    coordination_db = str(tmp_path / "archive-activity.sqlite3")
    original = store.load_forecast_snapshots
    observed = []

    def guarded(*args, **kwargs):
        with pytest.raises(RuntimeError, match="活动回测/研究任务"):
            with retention_guard(coordination_db):
                pass
        observed.append(True)
        return original(*args, **kwargs)

    store.load_forecast_snapshots = guarded
    try:
        store.record_forecast_snapshot(
            symbol="BTCUSDT",
            forecast_timestamp_ms=target - 3_600_000,
            target_funding_time_ms=target,
            predicted_funding_rate=0.001,
            source="ewma_baseline_v1",
        )
        store.record_settlement_events(
            "BTCUSDT",
            [{
                "timestamp_ms": target,
                "funding_rate": 0.0015,
                "mark_price": 100_000,
                "spot_price": 100_000,
                "spot_price_timestamp_ms": target - 1,
                "spot_price_source": "previous_closed_1m",
            }],
        )
        result = evaluate_stored_funding_forecast_accuracy(
            store,
            "BTCUSDT",
            start_time_ms=target,
            end_time_ms=target,
            activity_lock_database=coordination_db,
        )
        assert result["status"] == "success"
        assert observed == [True]
    finally:
        store.close()
