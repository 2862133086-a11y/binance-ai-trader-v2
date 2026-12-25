"""保守的样本外策略人工复核门槛测试。"""

import pytest

from backend.backtest.strategy_readiness import evaluate_strategy_readiness


def sample_result(*, bankrupt=False, trade_count=5, net_profit=6.0, drawdown=3.0):
    folds = []
    for index in range(6):
        folds.append({
            "fold": index + 1,
            "metrics": {
                "total_trades": trade_count,
                "total_profit": 10.0 if net_profit >= 0 else 2.0,
                "total_loss": 10.0 - net_profit if net_profit >= 0 else 2.0 - net_profit,
                "net_profit": net_profit,
                "max_drawdown": drawdown,
                "bankrupt": bankrupt,
            },
            "result": {"bankrupt": bankrupt},
        })
    return {
        "status": "success",
        "engine_config": {"initial_balance": 200.0},
        "folds": folds,
    }


def test_readiness_gate_allows_only_manual_review_after_all_thresholds_pass():
    result = evaluate_strategy_readiness(sample_result())

    assert result["decision"] == "ready_for_manual_review"
    assert result["eligible_for_manual_review"] is True
    assert result["automatic_promotion"] is False
    assert result["automatic_deployment"] is False
    assert result["failed_checks"] == []
    assert result["summary"]["total_trades"] == 30


def test_readiness_gate_rejects_insufficient_sample_and_negative_folds():
    result = evaluate_strategy_readiness(
        sample_result(trade_count=1, net_profit=-2.0)
    )

    assert result["decision"] == "not_ready"
    assert "minimum_trades" in result["failed_checks"]
    assert "minimum_profitable_fold_rate_pct" in result["failed_checks"]
    assert result["automatic_promotion"] is False


def test_readiness_gate_always_blocks_bankrupt_fold():
    result = evaluate_strategy_readiness(sample_result(bankrupt=True))

    assert result["decision"] == "not_ready"
    assert "no_bankrupt_folds" in result["failed_checks"]


def test_readiness_gate_validates_thresholds_and_fold_metrics():
    with pytest.raises(ValueError, match="未知参数"):
        evaluate_strategy_readiness(sample_result(), {"auto_promote": True})
    with pytest.raises(ValueError, match="正整数"):
        evaluate_strategy_readiness(sample_result(), {"minimum_trades": 0})

    invalid = sample_result()
    invalid["folds"][0]["metrics"]["net_profit"] = 999
    with pytest.raises(ValueError, match="不一致"):
        evaluate_strategy_readiness(invalid)


def test_readiness_gate_rejects_missing_bankruptcy_state():
    invalid = sample_result()
    invalid["folds"][0]["result"] = {}
    with pytest.raises(ValueError, match="破产状态"):
        evaluate_strategy_readiness(invalid)


def test_bankrupt_fold_with_over_100_percent_drawdown_is_blocked_not_discarded():
    result = evaluate_strategy_readiness(
        sample_result(bankrupt=True, drawdown=150.0)
    )

    assert result["decision"] == "not_ready"
    assert "no_bankrupt_folds" in result["failed_checks"]
    assert result["summary"]["worst_fold_drawdown_pct"] == 150.0
