import copy

import pytest

from backend.backtest.strategy_comparison import (
    compare_walk_forward_results,
)


def make_fold(
    warmup_start=0,
    test_start=100,
    test_end=200,
    total_profit=30,
    total_loss=20,
    total_trades=10,
    winning_trades=6,
    losing_trades=4,
    fees=1,
    drawdown=5,
):
    return {
        "warmup_start": warmup_start,
        "test_start": test_start,
        "test_end": test_end,
        "metrics": {
            "total_trades": total_trades,
            "winning_trades": winning_trades,
            "losing_trades": losing_trades,
            "total_profit": total_profit,
            "total_loss": total_loss,
            "net_profit": total_profit - total_loss,
            "total_fees": fees,
            "max_drawdown": drawdown,
        },
    }


def make_result(folds=None, engine_config=None):
    if folds is None:
        folds = [
            make_fold(),
            make_fold(
                warmup_start=100,
                test_start=200,
                test_end=300,
                total_profit=15,
                total_loss=20,
                total_trades=8,
                winning_trades=3,
                losing_trades=5,
                fees=0.8,
                drawdown=8,
            ),
        ]
    if engine_config is None:
        engine_config = {
            "initial_balance": 200,
            "fee_rate": 0.001,
            "slippage_rate": 0.0005,
        }
    return {
        "status": "success",
        "total_folds": len(folds),
        "engine_config": engine_config,
        "folds": folds,
    }


def test_compare_walk_forward_results_aggregates_shared_oos_windows():
    result = compare_walk_forward_results({
        "rule_v1": make_result(),
        "rule_v2": make_result([
            make_fold(
                total_profit=40,
                total_loss=10,
                total_trades=10,
                winning_trades=8,
                losing_trades=2,
                fees=1.2,
                drawdown=3,
            ),
            make_fold(
                warmup_start=100,
                test_start=200,
                test_end=300,
                total_profit=20,
                total_loss=5,
                total_trades=8,
                winning_trades=6,
                losing_trades=2,
                fees=0.9,
                drawdown=4,
            ),
        ]),
    })

    assert result["status"] == "success"
    assert result["strategies_compared"] == 2
    assert result["shared_test_windows"] == 2
    assert result["selection_status"] == "manual_review_required"
    assert result["selected_strategy"] is None
    assert result["summaries"][0]["total_trades"] == 18
    assert result["summaries"][0]["net_profit"] == 5
    assert result["summaries"][0]["worst_fold_max_drawdown"] == 8
    assert result["summaries"][1]["net_profit"] == 45


def test_comparison_rejects_different_test_windows():
    first = make_result()
    second = make_result()
    second["folds"][1]["test_end"] = 301

    with pytest.raises(ValueError, match="相同的样本外时间窗口"):
        compare_walk_forward_results({
            "v1": first,
            "v2": second,
        })


def test_comparison_rejects_different_engine_configurations():
    first = make_result()
    second = make_result(
        engine_config={
            "initial_balance": 200,
            "fee_rate": 0.002,
            "slippage_rate": 0.0005,
        }
    )

    with pytest.raises(ValueError, match="相同回测引擎配置"):
        compare_walk_forward_results({
            "v1": first,
            "v2": second,
        })


def test_comparison_rejects_net_profit_inconsistent_with_profit_and_loss():
    first = make_result()
    first["folds"][0]["metrics"]["net_profit"] = 999

    with pytest.raises(ValueError, match="净利润与盈亏不一致"):
        compare_walk_forward_results({
            "v1": first,
            "v2": make_result(),
        })


def test_comparison_rejects_invalid_metric_types():
    first = make_result()
    first["folds"][0]["metrics"]["total_trades"] = True

    with pytest.raises(ValueError, match="total_trades无效"):
        compare_walk_forward_results({
            "v1": first,
            "v2": make_result(),
        })


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"only_one": make_result()},
        {
            "bad": {
                "status": "success",
                "folds": [make_fold()],
            },
            "good": make_result(),
        },
    ],
)
def test_comparison_rejects_incomplete_inputs(payload):
    with pytest.raises(ValueError):
        compare_walk_forward_results(payload)



def test_comparison_reports_fold_return_stability_without_auto_selection():
    result = compare_walk_forward_results({
        "mixed": make_result(),
        "steady": make_result([
            make_fold(
                total_profit=40,
                total_loss=10,
                total_trades=10,
                winning_trades=8,
                losing_trades=2,
            ),
            make_fold(
                warmup_start=100,
                test_start=200,
                test_end=300,
                total_profit=25,
                total_loss=10,
                total_trades=8,
                winning_trades=6,
                losing_trades=2,
            ),
        ]),
    })

    mixed, steady = result["summaries"]
    assert mixed["fold_return_pct"] == [25.0, -2.5]
    assert mixed["median_fold_return_pct"] == 11.25
    assert mixed["worst_fold_return_pct"] == -2.5
    assert mixed["best_fold_return_pct"] == 25.0
    assert mixed["fold_return_stddev_pct"] == 13.75
    assert mixed["out_of_sample_consistency"] == "mixed"
    assert mixed["profitable_folds"] == 1
    assert mixed["losing_folds"] == 1

    assert steady["fold_return_pct"] == [15.0, 7.5]
    assert steady["out_of_sample_consistency"] == "positive_all_folds"
    assert steady["fold_return_stddev_pct"] == 3.75
    assert result["selected_strategy"] is None
    assert result["selection_status"] == "manual_review_required"


def test_comparison_rejects_invalid_initial_balance_for_return_normalization():
    invalid = make_result(engine_config={
        "initial_balance": 0,
        "fee_rate": 0.001,
        "slippage_rate": 0.0005,
    })
    with pytest.raises(ValueError, match="初始资金配置无效"):
        compare_walk_forward_results({
            "v1": invalid,
            "v2": make_result(),
        })
