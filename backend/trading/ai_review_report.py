"""可审计的AI辅助交易复盘报告。

先生成可追溯事实、分组和候选实验；不推断因果，不自动修改策略。
"""

from collections import defaultdict
from datetime import datetime, timezone
import math

from backend.trading.trade_review import review_trade


def _finite(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def generate_ai_review_report(
    trades,
    *,
    minimum_cluster_size=3,
    generated_at=None,
):
    """从已平仓交易生成证据引用报告和待研究假设。"""
    if not isinstance(trades, list):
        raise ValueError("trades必须是列表")
    if (
        isinstance(minimum_cluster_size, bool)
        or not isinstance(minimum_cluster_size, int)
        or not 2 <= minimum_cluster_size <= 100
    ):
        raise ValueError("minimum_cluster_size必须在2到100之间")
    if generated_at is None:
        generated_at = datetime.now(timezone.utc).isoformat()
    if not isinstance(generated_at, str) or not generated_at.strip():
        raise ValueError("generated_at必须是非空字符串")

    reviews = []
    evidence = []
    groups = defaultdict(list)
    risk_overruns = []
    seen_trade_refs = set()

    for index, trade in enumerate(trades):
        review = review_trade(trade)
        trade_ref = trade.get("trade_id") or trade.get("order_id") or f"trade:{index + 1}"
        if not isinstance(trade_ref, str) or not trade_ref.strip():
            raise ValueError(f"第{index + 1}笔交易引用无效")
        trade_ref = trade_ref.strip()
        if trade_ref in seen_trade_refs:
            raise ValueError(f"交易证据引用重复：{trade_ref}")
        seen_trade_refs.add(trade_ref)
        review = {**review, "trade_ref": trade_ref}
        reviews.append(review)

        group_key = (
            review["side"],
            review["is_altcoin"],
            review["exit_reason"],
        )
        groups[group_key].append(review)

        raw_r = review["r_multiple"]
        if raw_r < -1:
            risk_overruns.append(review)

        evidence.append({
            "trade_ref": trade_ref,
            "source_index": index,
            "symbol": review["symbol"],
            "side": review["side"],
            "is_altcoin": review["is_altcoin"],
            "exit_reason": review["exit_reason"],
            "outcome": review["outcome"],
            "gross_pnl": review["gross_pnl"],
            "fees": review["fees"],
            "net_pnl": review["net_pnl"],
            "planned_risk": review["planned_risk"],
            "r_multiple": review["r_multiple"],
            "fee_drag_percent": review["fee_drag_percent"],
            "exit_slippage_percent": review["exit_slippage_percent"],
        })

    wins = sum(item["outcome"] == "win" for item in reviews)
    losses = sum(item["outcome"] == "loss" for item in reviews)
    net_pnl = math.fsum(item["net_pnl"] for item in reviews)
    total_fees = math.fsum(item["fees"] for item in reviews)
    if not all(math.isfinite(value) for value in (net_pnl, total_fees)):
        raise ValueError("复盘汇总数值溢出")

    findings = []
    experiments = []
    group_summaries = []
    for key, items in sorted(
        groups.items(), key=lambda pair: (pair[0][0], pair[0][1], pair[0][2])
    ):
        side, is_altcoin, exit_reason = key
        avg_r = math.fsum(item["r_multiple"] for item in items) / len(items)
        group_net = math.fsum(item["net_pnl"] for item in items)
        summary = {
            "side": side,
            "is_altcoin": is_altcoin,
            "exit_reason": exit_reason,
            "trades": len(items),
            "wins": sum(item["outcome"] == "win" for item in items),
            "losses": sum(item["outcome"] == "loss" for item in items),
            "net_pnl": round(group_net, 8),
            "average_r_multiple": round(avg_r, 6),
            "evidence_refs": [item["trade_ref"] for item in items],
        }
        group_summaries.append(summary)
        if len(items) >= minimum_cluster_size and avg_r < 0:
            finding_id = f"negative_cluster:{side}:{'altcoin' if is_altcoin else 'major'}:{exit_reason}"
            findings.append({
                "finding_id": finding_id,
                "type": "negative_performance_cluster",
                "statement": (
                    f"{side}方向、{'山寨币' if is_altcoin else '非山寨币'}、"
                    f"{exit_reason}平仓组的平均R倍数为负"
                ),
                "sample_size": len(items),
                "average_r_multiple": round(avg_r, 6),
                "evidence_refs": summary["evidence_refs"],
                "causal_conclusion": None,
            })
            experiments.append({
                "finding_id": finding_id,
                "hypothesis": "比较该分组当前参数与更严格入场过滤参数",
                "scope": {
                    "side": side,
                    "is_altcoin": is_altcoin,
                    "exit_reason": exit_reason,
                },
                "baseline": {
                    "sample_size": len(items),
                    "average_r_multiple": round(avg_r, 6),
                    "net_pnl": round(group_net, 8),
                },
                "evidence_refs": list(summary["evidence_refs"]),
                "required_validation": [
                    "相同样本外时间窗口",
                    "计入手续费、滑点和跳空",
                    "保留未参与调参的独立测试集",
                ],
                "auto_apply": False,
            })

    if risk_overruns:
        findings.append({
            "finding_id": "loss_exceeded_planned_risk",
            "type": "planned_risk_overrun",
            "statement": "部分交易的实际净亏损超过复盘估算的初始计划风险",
            "sample_size": len(risk_overruns),
            "evidence_refs": [item["trade_ref"] for item in risk_overruns],
            "causal_conclusion": None,
        })

    return {
        "status": "success",
        "report_version": 1,
        "generated_at": generated_at,
        "total_trades": len(reviews),
        "summary": {
            "wins": wins,
            "losses": losses,
            "breakeven": len(reviews) - wins - losses,
            "net_pnl": round(net_pnl, 8),
            "fees": round(total_fees, 8),
            "average_r_multiple": round(
                math.fsum(item["r_multiple"] for item in reviews) / len(reviews), 6
            ) if reviews else 0,
        },
        "groups": group_summaries,
        "findings": findings,
        "candidate_experiments": experiments,
        "evidence": evidence,
        "causal_conclusions": [],
        "strategy_change_recommended": False,
        "automatic_strategy_update": False,
    }
