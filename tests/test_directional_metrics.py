"""方向性绩效和短仓独立资格测试。"""
import pytest

from backend.backtest.directional_metrics import (
    evaluate_short_side_readiness,
    summarize_directional_performance,
)


def trade(side="short", *, altcoin=False, pnl=1.0, fold=1, bankrupt=False):
    return {
        "side": side,
        "is_altcoin": altcoin,
        "net_pnl": pnl,
        "fees": 0.1,
        "risk_amount": 2.0,
        "walk_forward_fold": fold,
        "bankrupt": bankrupt,
    }


def test_directional_metrics_separate_long_short_and_altcoin_short():
    result = summarize_directional_performance([
        trade("long", pnl=2.0, fold=1),
        trade("short", pnl=1.0, fold=1),
        trade("short", altcoin=True, pnl=-0.5, fold=2),
    ])

    assert result["long"]["total_trades"] == 1
    assert result["short"]["total_trades"] == 2
    assert result["short"]["total_net_pnl"] == 0.5
    assert result["short"]["total_fees"] == 0.2
    assert result["altcoin_short"]["total_trades"] == 1
    assert result["altcoin_short"]["win_rate_pct"] == 0.0
    assert result["scope"] == "walk_forward_fold_trade_observations"


def test_short_readiness_requires_independent_sample_and_never_auto_approves():
    performance = summarize_directional_performance([
        trade("short", pnl=1.0, fold=1),
        trade("short", pnl=-0.2, fold=2),
    ])
    readiness = evaluate_short_side_readiness(performance)

    assert readiness["short"]["status"] == "not_ready"
    assert readiness["short"]["eligible_for_manual_paper_review"] is False
    assert readiness["altcoin_short"]["status"] == "insufficient_sample"
    assert readiness["automatic_short_approval"] is False
    assert readiness["automatic_execution"] is False


def test_short_readiness_allows_manual_review_only_after_all_checks_pass():
    trades = [
        trade("short", altcoin=True, pnl=1.0, fold=(index % 4) + 1)
        for index in range(20)
    ]
    readiness = evaluate_short_side_readiness(
        summarize_directional_performance(trades)
    )

    assert readiness["short"]["status"] == "ready_for_manual_review"
    assert readiness["short"]["eligible_for_manual_paper_review"] is True
    assert readiness["altcoin_short"]["status"] == "ready_for_manual_review"
    assert readiness["altcoin_short"]["eligible_for_manual_paper_review"] is True
    assert readiness["automatic_short_approval"] is False
    assert readiness["automatic_execution"] is False


def test_short_readiness_blocks_bankruptcy_and_bad_fold_drawdown():
    trades = [
        trade("short", pnl=-30.0 if index < 5 else 1.0,
              fold=(index % 4) + 1, bankrupt=index == 0)
        for index in range(20)
    ]
    readiness = evaluate_short_side_readiness(
        summarize_directional_performance(trades)
    )

    assert readiness["short"]["status"] == "not_ready"
    assert "no_bankrupt_trades" in readiness["short"]["failed_checks"]
    assert "maximum_worst_fold_drawdown_pct" in readiness["short"]["failed_checks"]


def test_directional_metrics_reject_invalid_trade_metadata_and_numbers():
    with pytest.raises(ValueError, match="方向或山寨币标记"):
        summarize_directional_performance([trade("short", altcoin="yes")])
    with pytest.raises(ValueError, match="risk_amount"):
        summarize_directional_performance([{**trade(), "risk_amount": 0}])
    with pytest.raises(ValueError, match="有限数字"):
        summarize_directional_performance([{**trade(), "net_pnl": float("nan")}])


def test_short_readiness_rejects_unknown_or_invalid_thresholds():
    performance = summarize_directional_performance([trade()])
    with pytest.raises(ValueError, match="未知参数"):
        evaluate_short_side_readiness(performance, {"auto_approve": True})
    with pytest.raises(ValueError, match="正整数"):
        evaluate_short_side_readiness(performance, {"minimum_trades": 0})
