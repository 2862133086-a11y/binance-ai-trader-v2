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




def one_long_strategy(_config):
    state = {"sent": False}

    def strategy(_history):
        if not state["sent"]:
            state["sent"] = True
            return {"signal": "long"}
        return "hold"

    return strategy


def test_registered_strategy_pipeline_uses_same_data_and_records_hashes(tmp_path):
    registry = StrategyRegistry(
        str(tmp_path / "strategy.sqlite3"),
        approver_keys={"operator": "operator-approval-secret-" + "x" * 32},
    )
    first = registry.register_candidate(
        "trend", {"trend_short_period": 5}, created_by="researcher",
    )
    second = registry.register_candidate(
        "trend", {"trend_short_period": 8}, created_by="researcher",
    )
    registry.promote(
        "trend", first["version"], approved_by="operator",
        expected_active_version=None, reason="baseline",
        approval_signature=registry.create_approval_signature(
            "promote", "trend", first["version"],
            approved_by="operator", expected_active_version=None,
            reason="baseline",
        ),
    )

    result = run_registered_strategy_experiments(
        registry=registry,
        strategy_id="trend",
        versions=[1, 2],
        prices=candles(200),
        dataset_metadata={
            "market": "spot", "symbol": "BTCUSDT", "interval": "5m",
        },
        strategy_builder=one_long_strategy,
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
    assert set(result["deflated_sharpe_ratio"]) == {"version_1", "version_2"}
    assert set(result["holm_multiple_testing"]) == {"version_1", "version_2"}
    assert all(
        item["deployment_authorized"] is False
        and item["strategy_promotion_authorized"] is False
        and item["effective_trials_scope"] == "strategy_versions_in_current_pipeline_run_only"
        for item in result["deflated_sharpe_ratio"].values()
    )
    assert all(
        item["status"] == "success"
        and item["deployment_authorized"] is False
        for item in result["holm_multiple_testing"].values()
    )
    assert all(
        item["family_wise_error_control"] is True
        and item["family_scope"] == "all_strategy_versions_in_current_pipeline_run"
        for item in result["holm_multiple_testing"].values()
    )
    assert result["pbo_diagnostic"] is None or (
        result["pbo_diagnostic"]["deployment_authorized"] is False
        and result["pbo_diagnostic"]["input_scope"] == "non_overlapping_walk_forward_oos_fold_returns"
    )
    assert result["market_regime_summary"]["lookahead_safe"] is True
    assert result["market_regime_summary"]["classified_candles"] > 0
    assert set(result["market_regime_attribution"]) == {"version_1", "version_2"}
    assert all(
        item["attribution"] == "signal_candle_regime"
        for item in result["market_regime_attribution"].values()
    )
    assert set(result["promotion_readiness"]) == {"version_1", "version_2"}
    assert all(
        item["automatic_promotion"] is False
        and item["automatic_deployment"] is False
        for item in result["promotion_readiness"].values()
    )
    assert all(
        item["decision"] == "not_ready"
        for item in result["promotion_readiness"].values()
    )
    assert all(
        item["trade_count"] > 0
        for item in result["market_regime_attribution"].values()
    )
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

    registry = StrategyRegistry(
        str(tmp_path / "strategy.sqlite3"),
        approver_keys={"operator": "operator-approval-secret-" + "x" * 32},
    )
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


def test_directional_short_metrics_are_reported_separately_and_never_auto_approve(tmp_path):
    registry = StrategyRegistry(str(tmp_path / "strategy.sqlite3"))
    registry.register_candidate("trend", {}, created_by="researcher")
    registry.register_candidate("trend", {"x": 1}, created_by="researcher")

    result = run_registered_strategy_experiments(
        registry=registry,
        strategy_id="trend",
        versions=[1, 2],
        prices=candles(200),
        dataset_metadata={
            "market": "spot", "symbol": "BTCUSDT", "interval": "5m",
        },
        strategy_builder=lambda config: lambda history: "hold",
        created_by="worker",
        warmup_candles=10,
        test_candles=10,
        minimum_folds=3,
    )

    for version in ("version_1", "version_2"):
        directional = result["directional_performance"][version]
        short_readiness = result["short_side_readiness"][version]
        assert directional["short"]["status"] == "no_trades"
        assert directional["altcoin_short"]["status"] == "no_trades"
        assert short_readiness["automatic_short_approval"] is False
        assert short_readiness["automatic_execution"] is False
        assert short_readiness["short"]["eligible_for_manual_paper_review"] is False


def test_collect_fold_trades_maps_local_entry_indices_to_full_dataset():
    from backend.backtest.strategy_pipeline import _collect_global_fold_trades

    result = _collect_global_fold_trades({
        "folds": [
            {
                "fold": 1,
                "warmup_start": 10,
                "test_start": 20,
                "test_end": 30,
                "result": {
                    "trades": [
                        {"entry_index": 12, "net_pnl": 5, "fees": 1},
                    ],
                },
            },
            {
                "fold": 2,
                "warmup_start": 30,
                "test_start": 40,
                "test_end": 50,
                "result": {
                    "trades": [
                        {"entry_index": 12, "net_pnl": -2, "fees": 0.5},
                    ],
                },
            },
        ],
    })

    assert [item["entry_index"] for item in result] == [22, 42]
    assert [item["execution_entry_index"] for item in result] == [22, 42]
    assert [item["regime_index"] for item in result] == [21, 41]
    assert [item["walk_forward_fold"] for item in result] == [1, 2]


def test_collect_fold_trades_rejects_invalid_local_entry_index():
    import pytest
    from backend.backtest.strategy_pipeline import _collect_global_fold_trades

    with pytest.raises(ValueError, match="entry_index"):
        _collect_global_fold_trades({
            "folds": [{
                "fold": 1,
                "warmup_start": 10,
                "test_start": 15,
                "test_end": 20,
                "result": {"trades": [{"entry_index": 10}]},
            }],
        })


def test_registered_strategy_pipeline_rejects_unknown_regime_config(tmp_path):
    import pytest

    registry = StrategyRegistry(str(tmp_path / "strategy.sqlite3"))
    registry.register_candidate("trend", {}, created_by="researcher")
    registry.register_candidate("trend", {"x": 1}, created_by="researcher")

    with pytest.raises(ValueError, match="未知参数"):
        run_registered_strategy_experiments(
            registry=registry,
            strategy_id="trend",
            versions=[1, 2],
            prices=candles(200),
            dataset_metadata={
                "market": "spot", "symbol": "BTCUSDT", "interval": "5m",
            },
            strategy_builder=lambda config: lambda history: "hold",
            created_by="worker",
            warmup_candles=10,
            test_candles=10,
            minimum_folds=3,
            regime_config={"unknown": 1},
        )
