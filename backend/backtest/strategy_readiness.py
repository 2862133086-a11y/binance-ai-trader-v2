"""保守的样本外策略晋级就绪度筛查。

本模块只给出是否值得进入人工复核的结论，不会晋级、激活或部署策略。
阈值是默认研究门槛，不代表收益保证，也不能替代独立样本和风险审查。
"""

import math
import statistics


_DEFAULTS = {
    "minimum_folds": 6,
    "minimum_trades": 30,
    "minimum_profitable_fold_rate_pct": 60.0,
    "minimum_profit_factor": 1.2,
    "maximum_worst_fold_drawdown_pct": 10.0,
    "minimum_median_fold_return_pct": 0.0,
    "maximum_worst_fold_loss_pct": 5.0,
}

_INTEGER_FIELDS = {"minimum_folds", "minimum_trades"}
_NONNEGATIVE_FIELDS = {
    "minimum_profit_factor",
    "maximum_worst_fold_drawdown_pct",
    "maximum_worst_fold_loss_pct",
}
_PERCENT_FIELDS = {
    "minimum_profitable_fold_rate_pct",
}


def _number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label}必须是有限数字")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{label}必须是有限数字") from None
    if not math.isfinite(result):
        raise ValueError(f"{label}必须是有限数字")
    return result


def _validate_config(config):
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise ValueError("readiness_config必须是对象")
    unknown = set(config) - set(_DEFAULTS)
    if unknown:
        raise ValueError("readiness_config包含未知参数")
    values = {**_DEFAULTS, **config}
    for field in _INTEGER_FIELDS:
        value = values[field]
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{field}必须是正整数")
    for field in _NONNEGATIVE_FIELDS:
        value = _number(values[field], field)
        if value < 0:
            raise ValueError(f"{field}不能为负数")
        values[field] = value
    for field in _PERCENT_FIELDS:
        value = _number(values[field], field)
        if not 0 <= value <= 100:
            raise ValueError(f"{field}必须在0到100之间")
        values[field] = value
    values["minimum_median_fold_return_pct"] = _number(
        values["minimum_median_fold_return_pct"],
        "minimum_median_fold_return_pct",
    )
    return values


def evaluate_strategy_readiness(walk_forward_result, config=None):
    """检查样本外结果是否达到人工复核门槛；绝不自动晋级。"""
    if (
        not isinstance(walk_forward_result, dict)
        or walk_forward_result.get("status") != "success"
        or not isinstance(walk_forward_result.get("folds"), list)
    ):
        raise ValueError("Walk-forward结果无效")
    folds = walk_forward_result["folds"]
    if not folds:
        raise ValueError("Walk-forward折列表不能为空")
    engine_config = walk_forward_result.get("engine_config")
    if not isinstance(engine_config, dict):
        raise ValueError("缺少回测引擎配置")
    initial_balance = _number(
        engine_config.get("initial_balance", 200.0), "initial_balance"
    )
    if initial_balance <= 0:
        raise ValueError("initial_balance必须大于0")
    thresholds = _validate_config(config)

    total_trades = 0
    fold_returns = []
    drawdowns = []
    profitable_folds = 0
    bankrupt_folds = []
    total_profit = 0.0
    total_loss = 0.0

    for index, fold in enumerate(folds, start=1):
        if not isinstance(fold, dict) or not isinstance(fold.get("metrics"), dict):
            raise ValueError(f"第{index}折结果格式无效")
        metrics = fold["metrics"]
        count = metrics.get("total_trades")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError(f"第{index}折total_trades无效")
        net_profit = _number(metrics.get("net_profit"), f"第{index}折net_profit")
        gross_profit = _number(
            metrics.get("total_profit"), f"第{index}折total_profit"
        )
        gross_loss = _number(metrics.get("total_loss"), f"第{index}折total_loss")
        drawdown = _number(metrics.get("max_drawdown"), f"第{index}折max_drawdown")
        result = fold.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("bankrupt"), bool):
            raise ValueError(f"第{index}折缺少有效破产状态")
        if (
            not isinstance(metrics.get("bankrupt"), bool)
            or metrics["bankrupt"] != result["bankrupt"]
        ):
            raise ValueError(f"第{index}折破产状态在结果与指标间不一致")
        if (
            gross_profit < 0
            or gross_loss < 0
            or drawdown < 0
            or (drawdown > 100 and not result["bankrupt"])
        ):
            raise ValueError(f"第{index}折风险/盈亏数据范围无效")
        if not math.isclose(
            net_profit, gross_profit - gross_loss,
            rel_tol=1e-8, abs_tol=1e-6,
        ):
            raise ValueError(f"第{index}折净盈亏与毛盈亏不一致")
        if result["bankrupt"]:
            bankrupt_folds.append(index)
        total_trades += count
        total_profit += gross_profit
        total_loss += gross_loss
        fold_return = net_profit / initial_balance * 100
        if not math.isfinite(fold_return):
            raise ValueError("折收益率计算溢出")
        fold_returns.append(fold_return)
        drawdowns.append(drawdown)
        if net_profit > 0:
            profitable_folds += 1

    if not all(math.isfinite(value) for value in (total_profit, total_loss)):
        raise ValueError("累计盈亏计算溢出")
    profit_factor = (
        total_profit / total_loss
        if total_loss > 0
        else "infinity" if total_profit > 0 else 0.0
    )
    if isinstance(profit_factor, float) and not math.isfinite(profit_factor):
        raise ValueError("盈利因子计算溢出")
    profitable_rate = profitable_folds / len(folds) * 100
    median_return = statistics.median(fold_returns)
    worst_return = min(fold_returns)
    worst_drawdown = max(drawdowns)

    checks = [
        ("minimum_folds", len(folds), thresholds["minimum_folds"],
         len(folds) >= thresholds["minimum_folds"]),
        ("minimum_trades", total_trades, thresholds["minimum_trades"],
         total_trades >= thresholds["minimum_trades"]),
        ("minimum_profitable_fold_rate_pct", profitable_rate,
         thresholds["minimum_profitable_fold_rate_pct"],
         profitable_rate >= thresholds["minimum_profitable_fold_rate_pct"]),
        ("minimum_profit_factor", profit_factor,
         thresholds["minimum_profit_factor"],
         profit_factor == "infinity" or profit_factor >= thresholds["minimum_profit_factor"]),
        ("maximum_worst_fold_drawdown_pct", worst_drawdown,
         thresholds["maximum_worst_fold_drawdown_pct"],
         worst_drawdown <= thresholds["maximum_worst_fold_drawdown_pct"]),
        ("minimum_median_fold_return_pct", median_return,
         thresholds["minimum_median_fold_return_pct"],
         median_return >= thresholds["minimum_median_fold_return_pct"]),
        ("maximum_worst_fold_loss_pct", abs(min(0.0, worst_return)),
         thresholds["maximum_worst_fold_loss_pct"],
         abs(min(0.0, worst_return)) <= thresholds["maximum_worst_fold_loss_pct"]),
        ("no_bankrupt_folds", bankrupt_folds, [],
         not bankrupt_folds),
    ]
    failures = [name for name, _, _, passed in checks if not passed]
    return {
        "status": "success",
        "decision": "ready_for_manual_review" if not failures else "not_ready",
        "eligible_for_manual_review": not failures,
        "automatic_promotion": False,
        "automatic_deployment": False,
        "failed_checks": failures,
        "checks": [
            {"name": name, "actual": actual, "threshold": threshold, "passed": passed}
            for name, actual, threshold, passed in checks
        ],
        "summary": {
            "folds": len(folds),
            "total_trades": total_trades,
            "profitable_folds": profitable_folds,
            "profitable_fold_rate_pct": round(profitable_rate, 4),
            "profit_factor": (
                round(profit_factor, 6)
                if isinstance(profit_factor, (int, float))
                else profit_factor
            ),
            "median_fold_return_pct": round(median_return, 6),
            "worst_fold_return_pct": round(worst_return, 6),
            "worst_fold_drawdown_pct": round(worst_drawdown, 6),
            "bankrupt_folds": bankrupt_folds,
        },
        "thresholds": thresholds,
        "warning": (
            "达到门槛只表示可进入人工复核；不代表策略已获批准、"
            "不保证未来收益，也不授权修改风控或连接真实账户。"
        ),
    }
