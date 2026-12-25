"""可审计AI辅助交易复盘报告测试。"""

import pytest

from backend.trading.ai_review_report import generate_ai_review_report


def losing_trade(trade_id):
    return {
        "trade_id": trade_id,
        "symbol": "BTCUSDT",
        "side": "long",
        "is_altcoin": False,
        "reason": "stop_loss",
        "quantity": 1,
        "entry_price": 100,
        "entry_reference_price": 99.9,
        "exit_price": 98,
        "exit_reference_price": 98.1,
        "stop_loss": 99,
        "take_profit": 110,
        "gross_pnl": -2,
        "entry_fee": 0.1,
        "exit_fee": 0.098,
        "fees": 0.198,
        "entry_slippage": 0.1,
        "exit_slippage": 0.1,
        "net_pnl": -2.198,
    }


def test_report_references_raw_trades_and_generates_nonbinding_hypotheses():
    trades = [losing_trade(f"trade-{index}") for index in range(3)]
    report = generate_ai_review_report(
        trades, minimum_cluster_size=3, generated_at="2026-12-25T00:00:00Z",
    )
    assert report["total_trades"] == 3
    assert report["summary"]["losses"] == 3
    assert report["findings"][0]["type"] == "negative_performance_cluster"
    assert report["findings"][0]["evidence_refs"] == [
        "trade-0", "trade-1", "trade-2",
    ]
    candidate = report["candidate_experiments"][0]
    assert candidate["auto_apply"] is False
    assert candidate["finding_id"] == report["findings"][0]["finding_id"]
    assert candidate["evidence_refs"] == ["trade-0", "trade-1", "trade-2"]
    assert candidate["baseline"]["sample_size"] == 3
    assert report["automatic_strategy_update"] is False
    assert report["causal_conclusions"] == []


def test_report_does_not_create_small_sample_performance_claims():
    report = generate_ai_review_report(
        [losing_trade("one"), losing_trade("two")],
        minimum_cluster_size=3,
    )
    assert not any(
        item["type"] == "negative_performance_cluster"
        for item in report["findings"]
    )


def test_report_rejects_invalid_trade_and_cluster_threshold():
    with pytest.raises(ValueError, match="minimum_cluster_size"):
        generate_ai_review_report([], minimum_cluster_size=1)
    with pytest.raises(ValueError, match="交易记录字段"):
        generate_ai_review_report([{"trade_id": "bad"}])



def test_report_rejects_duplicate_trade_evidence_references():
    first = losing_trade("duplicate-id")
    second = losing_trade("duplicate-id")
    with pytest.raises(ValueError, match="交易证据引用重复"):
        generate_ai_review_report([first, second])
