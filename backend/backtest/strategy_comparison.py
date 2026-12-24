"""Walk-forward策略实验对比。

只汇总相同样本外时间窗口的结果，不自动选择、部署或修改策略。
"""

import math
import statistics


def _valid_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _validate_fold(fold, strategy_name, index):
    if not isinstance(fold, dict):
        raise ValueError(f"{strategy_name}第{index + 1}折格式无效")

    for field in ("warmup_start", "test_start", "test_end"):
        value = fold.get(field)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(
                f"{strategy_name}第{index + 1}折的{field}无效"
            )

    if fold["test_end"] <= fold["test_start"]:
        raise ValueError(f"{strategy_name}第{index + 1}折测试区间无效")

    metrics = fold.get("metrics")
    if not isinstance(metrics, dict):
        raise ValueError(f"{strategy_name}第{index + 1}折缺少绩效统计")

    required = (
        "total_trades", "winning_trades", "losing_trades",
        "total_profit", "total_loss", "net_profit",
        "total_fees", "max_drawdown",
    )
    for field in required:
        if not _valid_number(metrics.get(field)):
            raise ValueError(
                f"{strategy_name}第{index + 1}折的{field}无效"
            )

    if (
        metrics["total_trades"] < 0
        or int(metrics["total_trades"]) != metrics["total_trades"]
        or metrics["winning_trades"] < 0
        or int(metrics["winning_trades"]) != metrics["winning_trades"]
        or metrics["losing_trades"] < 0
        or int(metrics["losing_trades"]) != metrics["losing_trades"]
        or metrics["winning_trades"] + metrics["losing_trades"]
        > metrics["total_trades"]
        or metrics["total_profit"] < 0
        or metrics["total_loss"] < 0
        or metrics["total_fees"] < 0
        or metrics["max_drawdown"] < 0
    ):
        raise ValueError(f"{strategy_name}第{index + 1}折的绩效数据范围无效")

    if not math.isclose(
        metrics["net_profit"],
        metrics["total_profit"] - metrics["total_loss"],
        rel_tol=1e-8,
        abs_tol=1e-6,
    ):
        raise ValueError(
            f"{strategy_name}第{index + 1}折净利润与盈亏不一致"
        )

    return fold["warmup_start"], fold["test_start"], fold["test_end"]


def _safe_sum(values, label):
    try:
        result = math.fsum(values)
    except (ArithmeticError, ValueError):
        raise ValueError(f"{label}计算异常") from None
    if not math.isfinite(result):
        raise ValueError(f"{label}计算结果无效")
    return result


def _summarize_strategy(strategy_name, folds, initial_balance):
    metrics = [fold["metrics"] for fold in folds]
    total_trades = sum(int(item["total_trades"]) for item in metrics)
    winning_trades = sum(int(item["winning_trades"]) for item in metrics)
    losing_trades = sum(int(item["losing_trades"]) for item in metrics)
    total_profit = _safe_sum(
        [float(item["total_profit"]) for item in metrics], "总盈利"
    )
    total_loss = _safe_sum(
        [float(item["total_loss"]) for item in metrics], "总亏损"
    )
    net_profit = _safe_sum(
        [float(item["net_profit"]) for item in metrics], "净利润"
    )
    total_fees = _safe_sum(
        [float(item["total_fees"]) for item in metrics], "总费用"
    )

    profit_factor = (
        total_profit / total_loss
        if total_loss > 0
        else "infinity" if total_profit > 0 else 0
    )
    if isinstance(profit_factor, float) and not math.isfinite(profit_factor):
        raise ValueError("汇总盈亏因子无效")

    fold_profits = [float(item["net_profit"]) for item in metrics]
    fold_returns = [
        value / initial_balance * 100 for value in fold_profits
    ]
    if not all(math.isfinite(value) for value in fold_returns):
        raise ValueError("折收益率计算结果无效")

    profitable_folds = sum(value > 0 for value in fold_profits)
    losing_folds = sum(value < 0 for value in fold_profits)
    try:
        fold_return_stddev = statistics.pstdev(fold_returns)
    except (ArithmeticError, ValueError, OverflowError):
        raise ValueError("样本外折收益波动计算异常") from None
    if not math.isfinite(fold_return_stddev):
        raise ValueError("样本外折收益波动计算结果无效")

    if profitable_folds == len(folds):
        consistency = "positive_all_folds"
    elif losing_folds == len(folds):
        consistency = "negative_all_folds"
    else:
        consistency = "mixed"

    return {
        "strategy": strategy_name,
        "folds": len(folds),
        "total_trades": total_trades,
        "winning_trades": winning_trades,
        "losing_trades": losing_trades,
        "win_rate": round(winning_trades / total_trades * 100, 4)
        if total_trades else 0,
        "total_profit": round(total_profit, 8),
        "total_loss": round(total_loss, 8),
        "net_profit": round(net_profit, 8),
        "total_fees": round(total_fees, 8),
        "profit_factor": round(profit_factor, 6)
        if isinstance(profit_factor, (int, float)) else profit_factor,
        "expectancy_per_trade": round(net_profit / total_trades, 8)
        if total_trades else 0,
        "worst_fold_max_drawdown": round(
            max(float(item["max_drawdown"]) for item in metrics), 8
        ),
        "profitable_folds": profitable_folds,
        "losing_folds": losing_folds,
        "fold_profitability_rate": round(
            profitable_folds / len(folds) * 100, 4
        ),
        "fold_return_pct": [round(value, 8) for value in fold_returns],
        "median_fold_return_pct": round(
            statistics.median(fold_returns), 8
        ),
        "worst_fold_return_pct": round(min(fold_returns), 8),
        "best_fold_return_pct": round(max(fold_returns), 8),
        "fold_return_stddev_pct": round(fold_return_stddev, 8),
        "out_of_sample_consistency": consistency,
    }


def compare_walk_forward_results(strategy_results):
    """对比多套策略在完全相同样本外窗口中的表现。

    每折收益率均以相同初始资金为分母，不能将各折视为连续复利账户。
    本函数不会根据单一指标自动选出赢家。
    """
    if not isinstance(strategy_results, dict) or len(strategy_results) < 2:
        raise ValueError("至少需要两套策略的Walk-forward结果")

    validated = {}
    reference_windows = None
    reference_engine_config = None

    for strategy_name, result in strategy_results.items():
        if not isinstance(strategy_name, str) or not strategy_name.strip():
            raise ValueError("策略名称必须是非空字符串")
        if (
            not isinstance(result, dict)
            or result.get("status") != "success"
            or not isinstance(result.get("folds"), list)
            or not result["folds"]
        ):
            raise ValueError(f"{strategy_name}的Walk-forward结果无效")

        engine_config = result.get("engine_config")
        if not isinstance(engine_config, dict):
            raise ValueError(
                f"{strategy_name}缺少回测引擎配置，无法保证比较公平"
            )
        initial_balance = engine_config.get("initial_balance", 200.0)
        if not _valid_number(initial_balance) or initial_balance <= 0:
            raise ValueError(f"{strategy_name}的初始资金配置无效")

        windows = [
            _validate_fold(fold, strategy_name, index)
            for index, fold in enumerate(result["folds"])
        ]
        if reference_engine_config is None:
            reference_engine_config = engine_config
        elif engine_config != reference_engine_config:
            raise ValueError("策略必须使用相同回测引擎配置才能比较")
        if reference_windows is None:
            reference_windows = windows
        elif windows != reference_windows:
            raise ValueError("策略必须使用完全相同的样本外时间窗口才能比较")

        validated[strategy_name] = (
            result["folds"], float(initial_balance)
        )

    summaries = [
        _summarize_strategy(name, folds, initial_balance)
        for name, (folds, initial_balance) in validated.items()
    ]
    return {
        "status": "success",
        "strategies_compared": len(summaries),
        "shared_test_windows": len(reference_windows),
        "shared_engine_config": reference_engine_config,
        "summaries": summaries,
        "selection_status": "manual_review_required",
        "selected_strategy": None,
        "warning": (
            "样本外统计不保证未来表现；不得仅凭总收益自动部署策略。"
            "还需检查回撤、各折稳定性、费用敏感性和市场环境覆盖。"
        ),
    }
