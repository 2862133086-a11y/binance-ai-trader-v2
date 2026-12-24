"""注册策略版本的同数据集Walk-forward实验流水线测试。"""

from backend.backtest.strategy_pipeline import run_registered_strategy_experiments
from backend.strategy.registry import StrategyRegistry


def candles(count=50):
    result = []
    for index in range(count):
        price = 100 + index * 0.1
        result.append({
            "open_time": index * 300_000,
            "close_time": (index + 1) * 300_000 - 1,
            "open": price,
            "high": price + 1,
            "low": price - 1,
            "close": price + 0.2,
            "volume": 1000 + index,
        })
    return result


def test_registered_strategy_pipeline_uses_same_data_and_records_hashes(tmp_path):
    registry = StrategyRegistry(str(tmp_path / "strategy.sqlite3"))
    first = registry.register_candidate(
        "trend", {"trend_short_period": 5}, created_by="researcher",
    )
    second = registry.register_candidate(
        "trend", {"trend_short_period": 8}, created_by="researcher",
    )
    registry.promote(
        "trend", first["version"], approved_by="operator",
        expected_active_version=None, reason="baseline",
    )

    result = run_registered_strategy_experiments(
        registry=registry,
        strategy_id="trend",
        versions=[1, 2],
        prices=candles(),
        dataset_metadata={
            "market": "spot", "symbol": "BTCUSDT", "interval": "5m",
        },
        strategy_builder=lambda config: (
            lambda: (lambda history: "hold")
        ),
        created_by="backtest-worker",
        warmup_candles=10,
        test_candles=10,
        step_candles=10,
        engine_config={"initial_balance": 200},
        minimum_folds=3,
    )
    assert result["status"] == "success"
    assert result["dataset_sha256"]
    assert result["selected_strategy"] is None
    assert result["deployment_authorized"] is False
    assert len(result["registry_records"]) == 2
    experiments = registry.list_experiments("trend")
    assert len(experiments) == 2
    assert {item["dataset_sha256"] for item in experiments} == {
        result["dataset_sha256"],
    }
    assert all(
        item["metrics"]["deployment_authorized"] is False
        for item in experiments
    )
    assert {
        item["metrics"]["comparison"]["strategy"]
        for item in experiments
    } == {"version_1", "version_2"}


def test_registered_strategy_pipeline_rejects_bad_dataset_and_versions(tmp_path):
    import pytest

    registry = StrategyRegistry(str(tmp_path / "strategy.sqlite3"))
    registry.register_candidate("trend", {}, created_by="researcher")
    registry.register_candidate("trend", {"x": 1}, created_by="researcher")
    with pytest.raises(ValueError, match="连续性检查"):
        run_registered_strategy_experiments(
            registry=registry,
            strategy_id="trend",
            versions=[1, 2],
            prices=candles()[:10] + candles()[11:],
            dataset_metadata={
                "market": "spot", "symbol": "BTCUSDT", "interval": "5m",
            },
            strategy_builder=lambda config: lambda: (lambda history: "hold"),
            created_by="worker",
            warmup_candles=2,
            test_candles=2,
            minimum_folds=2,
        )
