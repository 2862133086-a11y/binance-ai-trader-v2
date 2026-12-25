"""Walk-forward交易按方向与山寨币属性拆分的风险绩效报告。

只分析样本外成交记录；短仓/山寨币短仓资格独立于整体策略晋级，
任何结果都不会自动批准做空或修改账户风控。
"""
import math
from collections import defaultdict


def _finite(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label}必须是有限数字")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{label}必须是有限数字") from None
    if not math.isfinite(result):
        raise ValueError(f"{label}必须是有限数字")
    return result


def _drawdown_pct(pnls, initial_balance):
    equity = float(initial_balance)
    peak = equity
    maximum = 0.0
    for pnl in pnls:
        equity += pnl
        if not math.isfinite(equity):
            raise ValueError("方向分组权益计算溢出")
        peak = max(peak, equity)
        if peak > 0:
            maximum = max(maximum, (peak - equity) / peak * 100)
    return round(maximum, 6)


def _summarize_group(trades, initial_balance):
    if not trades:
        return {
            "status": "no_trades",
            "total_trades": 0,
            "active_fold_count": 0,
            "total_net_pnl": 0.0,
            "total_fees": 0.0,
            "win_rate_pct": None,
            "profit_factor": None,
            "average_r_multiple": None,
            "profitable_fold_rate_pct": None,
            "worst_fold_drawdown_pct": None,
            "bankrupt_trade_count": 0,
        }

    folds = defaultdict(list)
    net_pnls = []
    fees = []
    winners = 0
    gross_profit = 0.0
    gross_loss = 0.0
    r_values = []
    bankrupt_count = 0

    for index, trade in enumerate(trades, start=1):
        if not isinstance(trade, dict):
            raise ValueError(f"第{index}笔方向交易记录格式无效")
        pnl = _finite(trade.get("net_pnl"), f"第{index}笔net_pnl")
        fee = _finite(trade.get("fees"), f"第{index}笔fees")
        risk = _finite(trade.get("risk_amount"), f"第{index}笔risk_amount")
        fold = trade.get("walk_forward_fold")
        bankrupt = trade.get("bankrupt", False)
        if isinstance(fold, bool) or not isinstance(fold, int) or fold <= 0:
            raise ValueError(f"第{index}笔walk_forward_fold无效")
        if not isinstance(bankrupt, bool):
            raise ValueError(f"第{index}笔bankrupt标记无效")
        if fee < 0:
            raise ValueError(f"第{index}笔fees不能为负数")
        if risk <= 0:
            raise ValueError(f"第{index}笔risk_amount必须大于零")
        net_pnls.append(pnl)
        fees.append(fee)
        folds[fold].append(pnl)
        if pnl > 0:
            winners += 1
            gross_profit += pnl
        elif pnl < 0:
            gross_loss += abs(pnl)
        r_values.append(pnl / risk)
        bankrupt_count += int(bankrupt)

    total_net_pnl = sum(net_pnls)
    total_fees = sum(fees)
    average_r = sum(r_values) / len(r_values)
    if not all(math.isfinite(value) for value in (
        gross_profit, gross_loss, total_net_pnl, total_fees, average_r, *r_values,
    )):
        raise ValueError("方向分组绩效累计溢出")
    fold_pnls = [sum(values) for values in folds.values()]
    if not all(math.isfinite(value) for value in fold_pnls):
        raise ValueError("方向分组折收益累计溢出")
    profitable_folds = sum(value > 0 for value in fold_pnls)
    profit_factor = (
        gross_profit / gross_loss
        if gross_loss > 0
        else "infinity" if gross_profit > 0 else 0.0
    )
    if isinstance(profit_factor, float) and not math.isfinite(profit_factor):
        profit_factor = "infinity"
    worst_drawdown = max(
        (_drawdown_pct(values, initial_balance) for values in folds.values()),
        default=0.0,
    )
    return {
        "status": "available",
        "total_trades": len(trades),
        "active_fold_count": len(folds),
        "total_net_pnl": round(total_net_pnl, 8),
        "total_fees": round(total_fees, 8),
        "win_rate_pct": round(winners / len(trades) * 100, 6),
        "profit_factor": (
            round(profit_factor, 6)
            if isinstance(profit_factor, (int, float))
            else profit_factor
        ),
        "average_r_multiple": round(average_r, 6),
        "profitable_fold_rate_pct": round(
            profitable_folds / len(folds) * 100, 6
        ),
        "worst_fold_drawdown_pct": worst_drawdown,
        "bankrupt_trade_count": bankrupt_count,
    }


def summarize_directional_performance(trades, initial_balance=200.0):
    """输出long/short/altcoin-short独立统计，保留折级样本外维度。"""
    if not isinstance(trades, list):
        raise ValueError("trades必须是列表")
    balance = _finite(initial_balance, "initial_balance")
    if balance <= 0:
        raise ValueError("initial_balance必须大于零")

    groups = {"long": [], "short": [], "altcoin_short": []}
    for index, trade in enumerate(trades, start=1):
        if not isinstance(trade, dict):
            raise ValueError(f"第{index}笔交易记录格式无效")
        side = trade.get("side")
        is_altcoin = trade.get("is_altcoin")
        if not isinstance(side, str) or side not in {"long", "short"} or not isinstance(is_altcoin, bool):
            raise ValueError(f"第{index}笔交易方向或山寨币标记无效")
        groups[side].append(trade)
        if side == "short" and is_altcoin:
            groups["altcoin_short"].append(trade)

    return {
        "scope": "walk_forward_fold_trade_observations",
        "initial_balance_per_fold": balance,
        "long": _summarize_group(groups["long"], balance),
        "short": _summarize_group(groups["short"], balance),
        "altcoin_short": _summarize_group(groups["altcoin_short"], balance),
        "warning": (
            "各折按独立初始余额计算方向分组回撤；重叠Walk-forward测试折中的"
            "重复交易属于不同折的样本外观察，不应当作唯一实盘交易。"
        ),
    }


def evaluate_short_side_readiness(performance, config=None):
    """短仓和山寨币短仓分别判断是否值得进入人工纸面验证复核。"""
    defaults = {
        "minimum_trades": 20,
        "minimum_active_folds": 4,
        "minimum_profitable_fold_rate_pct": 60.0,
        "minimum_profit_factor": 1.2,
        "maximum_worst_fold_drawdown_pct": 10.0,
    }
    if config is None:
        config = {}
    if not isinstance(config, dict) or set(config) - set(defaults):
        raise ValueError("short_readiness_config无效或包含未知参数")
    thresholds = {**defaults, **config}
    for key in ("minimum_trades", "minimum_active_folds"):
        value = thresholds[key]
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{key}必须是正整数")
    for key in (
        "minimum_profitable_fold_rate_pct",
        "minimum_profit_factor",
        "maximum_worst_fold_drawdown_pct",
    ):
        value = _finite(thresholds[key], key)
        if value < 0 or (
            key == "minimum_profitable_fold_rate_pct" and value > 100
        ):
            raise ValueError(f"{key}阈值范围无效")
        thresholds[key] = value

    if not isinstance(performance, dict):
        raise ValueError("directional_performance必须是对象")

    def evaluate(name):
        metrics = performance.get(name)
        if not isinstance(metrics, dict):
            raise ValueError(f"缺少{name}方向绩效")
        if metrics.get("status") != "available":
            return {
                "status": "insufficient_sample",
                "eligible_for_manual_paper_review": False,
                "failed_checks": ["no_trades"],
                "checks": [],
            }
        values = {
            "total_trades": metrics.get("total_trades"),
            "active_fold_count": metrics.get("active_fold_count"),
            "profitable_fold_rate_pct": metrics.get("profitable_fold_rate_pct"),
            "profit_factor": metrics.get("profit_factor"),
            "worst_fold_drawdown_pct": metrics.get("worst_fold_drawdown_pct"),
            "bankrupt_trade_count": metrics.get("bankrupt_trade_count"),
        }
        for key in ("total_trades", "active_fold_count", "bankrupt_trade_count"):
            value = values[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name}.{key}无效")
        if values["total_trades"] <= 0 or values["active_fold_count"] <= 0:
            raise ValueError(f"{name}可用样本必须包含交易和有效折")
        for key, value in values.items():
            if key in {"total_trades", "active_fold_count", "bankrupt_trade_count"}:
                continue
            if key == "profit_factor" and value == "infinity":
                continue
            _finite(value, f"{name}.{key}")

        checks = [
            ("minimum_trades", values["total_trades"], thresholds["minimum_trades"],
             values["total_trades"] >= thresholds["minimum_trades"]),
            ("minimum_active_folds", values["active_fold_count"], thresholds["minimum_active_folds"],
             values["active_fold_count"] >= thresholds["minimum_active_folds"]),
            ("minimum_profitable_fold_rate_pct", values["profitable_fold_rate_pct"],
             thresholds["minimum_profitable_fold_rate_pct"],
             values["profitable_fold_rate_pct"] >= thresholds["minimum_profitable_fold_rate_pct"]),
            ("minimum_profit_factor", values["profit_factor"], thresholds["minimum_profit_factor"],
             values["profit_factor"] == "infinity" or values["profit_factor"] >= thresholds["minimum_profit_factor"]),
            ("maximum_worst_fold_drawdown_pct", values["worst_fold_drawdown_pct"],
             thresholds["maximum_worst_fold_drawdown_pct"],
             values["worst_fold_drawdown_pct"] <= thresholds["maximum_worst_fold_drawdown_pct"]),
            ("no_bankrupt_trades", values["bankrupt_trade_count"], 0,
             values["bankrupt_trade_count"] == 0),
        ]
        failures = [name for name, _, _, passed in checks if not passed]
        return {
            "status": "ready_for_manual_review" if not failures else "not_ready",
            "eligible_for_manual_paper_review": not failures,
            "failed_checks": failures,
            "checks": [
                {"name": key, "actual": actual, "threshold": threshold, "passed": passed}
                for key, actual, threshold, passed in checks
            ],
        }

    return {
        "short": evaluate("short"),
        "altcoin_short": evaluate("altcoin_short"),
        "automatic_short_approval": False,
        "automatic_execution": False,
        "warning": (
            "通过门槛仅代表可进入人工纸面验证复核，不批准真实做空，"
            "不绕过short_approved、账户风险限额或其他执行安全门禁。"
        ),
        "thresholds": thresholds,
    }
