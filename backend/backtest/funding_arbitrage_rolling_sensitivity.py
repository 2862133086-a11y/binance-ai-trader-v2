"""资金费率套利参数敏感性与滚动样本外窗口研究。

所有参数组合都在预先划分的时间窗口中独立运行；不会挑选赢家或部署。
窗口重叠时，统计是窗口观察值而不是去重后的独立交易。
"""

import copy
import itertools
import math
import statistics

from backend.backtest.funding_arbitrage_backtest import (
    run_funding_arbitrage_backtest,
)


_PARAMETER_BOUNDS = {
    "fee_rate": (0.0, 0.01, False),
    "slippage_rate": (0.0, 0.02, False),
    "max_notional_percent": (0.0, 0.5, True),
    "max_leg_mismatch_percent": (0.0, 0.05, False),
    "funding_haircut": (0.0, 1.0, True),
    "basis_risk_buffer_rate": (0.0, 0.02, False),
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


def _validate_grid(parameter_grid):
    if parameter_grid is None:
        parameter_grid = {}
    if not isinstance(parameter_grid, dict):
        raise ValueError("parameter_grid必须是对象")
    unknown = set(parameter_grid) - set(_PARAMETER_BOUNDS)
    if unknown:
        raise ValueError("parameter_grid包含未知参数")
    fields = sorted(parameter_grid)
    values_by_field = []
    for field in fields:
        values = parameter_grid[field]
        if not isinstance(values, list) or not 1 <= len(values) <= 10:
            raise ValueError(f"{field}必须是1到10个值的列表")
        lower, upper, exclusive_lower = _PARAMETER_BOUNDS[field]
        normalized = []
        for value in values:
            number = _number(value, field)
            if (
                number < lower
                or number > upper
                or (exclusive_lower and number <= lower)
            ):
                raise ValueError(f"{field}超出允许范围")
            normalized.append(number)
        if len(set(normalized)) != len(normalized):
            raise ValueError(f"{field}参数值不能重复")
        values_by_field.append(normalized)
    combinations = 1
    for values in values_by_field:
        combinations *= len(values)
        if combinations > 50:
            raise ValueError("参数组合数量不能超过50")
    return [
        dict(zip(fields, values))
        for values in itertools.product(*values_by_field)
    ] if fields else [{}]


def _summarize_window(result):
    trades = result["trades"]
    funding_income = math.fsum(
        float(item["funding_income_usdt"]) for item in trades
    )
    borrow_cost = math.fsum(
        float(item["borrow_cost_usdt"]) for item in trades
    )
    if not math.isfinite(funding_income) or not math.isfinite(borrow_cost):
        raise ValueError("资金费/借币成本汇总溢出")
    final_balance = float(result["final_balance"])
    return {
        "status": "success",
        "initial_balance": result["initial_balance"],
        "final_balance": result["final_balance"],
        "net_profit_usdt": result["net_profit_usdt"],
        "return_percent": result["return_percent"],
        "max_drawdown_percent": result["max_drawdown_percent"],
        "closed_trades": result["closed_trades"],
        "skipped_signals": result["skipped_signals"],
        "win_rate_percent": result["win_rate_percent"],
        "funding_income_usdt": round(funding_income, 8),
        "borrow_cost_usdt": round(borrow_cost, 8),
        "bankrupt": final_balance <= 0,
    }


def run_funding_arbitrage_rolling_sensitivity(
    signals,
    parameter_grid=None,
    *,
    initial_balance=200.0,
    fee_rate=0.001,
    slippage_rate=0.0005,
    max_notional_percent=0.5,
    max_leg_mismatch_percent=0.01,
    window_size=25,
    step_size=None,
    minimum_folds=3,
):
    """对预先定义的参数网格执行滚动时间窗口敏感性分析。"""
    if not isinstance(signals, list) or not signals:
        raise ValueError("signals必须是非空列表")
    if (
        isinstance(window_size, bool)
        or not isinstance(window_size, int)
        or window_size <= 0
    ):
        raise ValueError("window_size必须是正整数")
    if step_size is None:
        step_size = window_size
    if (
        isinstance(step_size, bool)
        or not isinstance(step_size, int)
        or step_size <= 0
    ):
        raise ValueError("step_size必须是正整数")
    if (
        isinstance(minimum_folds, bool)
        or not isinstance(minimum_folds, int)
        or not 2 <= minimum_folds <= 20
    ):
        raise ValueError("minimum_folds必须在2到20之间")
    if len(signals) > 20_000:
        raise ValueError("signals超过滚动分析上限")

    # 先用完整时间序列做一次基准校验，确保排序、持有区间和实际结算事件完整。
    baseline = run_funding_arbitrage_backtest(
        copy.deepcopy(signals),
        initial_balance=initial_balance,
        fee_rate=fee_rate,
        slippage_rate=slippage_rate,
        max_notional_percent=max_notional_percent,
        max_leg_mismatch_percent=max_leg_mismatch_percent,
    )
    combinations = _validate_grid(parameter_grid)
    windows = [
        (start, start + window_size)
        for start in range(0, len(signals) - window_size + 1, step_size)
    ]
    if len(windows) < minimum_folds:
        raise ValueError(
            f"有效滚动窗口不足：需要至少{minimum_folds}折，实际{len(windows)}折"
        )
    if len(windows) > 20:
        raise ValueError("滚动窗口不能超过20折")
    total_signal_evaluations = (
        len(combinations) * sum(end - start for start, end in windows)
    )
    if total_signal_evaluations > 500_000:
        raise ValueError("参数组合与滚动窗口的总信号评估量超过50万上限")

    results = []
    for combination_index, parameters in enumerate(combinations, start=1):
        fold_results = []
        for fold_number, (start, end) in enumerate(windows, start=1):
            fold_signals = copy.deepcopy(signals[start:end])
            per_signal_parameters = {
                key: parameters[key]
                for key in ("funding_haircut", "basis_risk_buffer_rate")
                if key in parameters
            }
            if per_signal_parameters:
                for signal in fold_signals:
                    signal.update(per_signal_parameters)
            engine_parameters = {
                key: parameters[key]
                for key in (
                    "fee_rate",
                    "slippage_rate",
                    "max_notional_percent",
                    "max_leg_mismatch_percent",
                )
                if key in parameters
            }
            run_parameters = {
                "initial_balance": initial_balance,
                "fee_rate": fee_rate,
                "slippage_rate": slippage_rate,
                "max_notional_percent": max_notional_percent,
                "max_leg_mismatch_percent": max_leg_mismatch_percent,
            }
            run_parameters.update(engine_parameters)
            result = run_funding_arbitrage_backtest(
                fold_signals,
                **run_parameters,
            )
            fold_summary = _summarize_window(result)
            fold_summary.update({
                "fold": fold_number,
                "signal_start_index": start,
                "signal_end_index_exclusive": end,
            })
            fold_results.append(fold_summary)

        fold_returns = [item["return_percent"] for item in fold_results]
        total_trades = sum(item["closed_trades"] for item in fold_results)
        total_net = math.fsum(item["net_profit_usdt"] for item in fold_results)
        if not math.isfinite(total_net):
            raise ValueError("滚动窗口净盈亏汇总溢出")
        results.append({
            "parameter_set_id": f"set_{combination_index}",
            "parameters": parameters,
            "folds": len(fold_results),
            "total_closed_trades_across_windows": total_trades,
            "total_skipped_signals_across_windows": sum(
                item["skipped_signals"] for item in fold_results
            ),
            "sum_of_independent_window_net_profit_usdt": round(total_net, 8),
            "median_window_return_percent": round(
                statistics.median(fold_returns), 8
            ),
            "worst_window_return_percent": round(min(fold_returns), 8),
            "worst_window_drawdown_percent": round(
                max(item["max_drawdown_percent"] for item in fold_results), 8
            ),
            "profitable_windows": sum(value > 0 for value in fold_returns),
            "fold_results": fold_results,
        })

    return {
        "status": "success",
        "mode": "rolling_out_of_sample_parameter_sensitivity",
        "baseline_full_period": _summarize_window(baseline),
        "window_size_signals": window_size,
        "step_size_signals": step_size,
        "window_count": len(windows),
        "overlapping_windows": step_size < window_size,
        "window_observation_scope": (
            "overlapping_fold_observations"
            if step_size < window_size
            else "non_overlapping_fold_observations"
        ),
        "parameter_sets": results,
        "selected_parameters": None,
        "automatic_strategy_selection": False,
        "deployment_authorized": False,
        "warning": (
            "每个窗口独立重置初始模拟余额；窗口净利润之和不是连续复利账户收益。"
            "参数组合是预先给定的敏感性分析，不进行训练期自动寻优。"
            "重叠窗口会重复计算部分信号；预测必须在各自入场时点可得。"
            "回测仍不覆盖真实逐档盘口、保证金强平、借币召回和网络延迟。"
        ),
    }
