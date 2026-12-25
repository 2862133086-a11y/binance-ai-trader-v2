"""资金费率套利参数敏感性与滚动Walk-forward样本外评估。"""
import itertools
import math
import statistics

from backend.backtest.funding_arbitrage_backtest import (
    run_funding_arbitrage_backtest,
)
from backend.backtest.candidate_universe import validate_candidate_universe


def _valid_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _parameter_combinations(parameter_grid, defaults):
    if parameter_grid is None:
        parameter_grid = {}
    if not isinstance(parameter_grid, dict):
        raise ValueError("parameter_grid必须是字典")
    bounds = {
        "basis_risk_buffer_rate": (0.0, 0.02, True),
        "funding_haircut": (0.0, 1.0, False),
        "fee_rate": (0.0, 0.01, True),
        "slippage_rate": (0.0, 0.02, True),
        "max_notional_percent": (0.0, 0.5, False),
        "max_leg_mismatch_percent": (0.0, 0.05, True),
        "notional_multiplier": (0.0, 2.0, False),
    }
    unknown = set(parameter_grid) - set(bounds)
    if unknown:
        raise ValueError(f"参数网格包含未知字段：{sorted(unknown)}")
    keys = list(parameter_grid)
    value_lists = []
    for key in keys:
        values = parameter_grid[key]
        if not isinstance(values, list) or not values or len(values) > 10:
            raise ValueError(f"{key}必须是1到10个值的列表")
        lower, upper, lower_inclusive = bounds[key]
        for value in values:
            if not _valid_number(value):
                raise ValueError(f"{key}必须是有限数字")
            if lower_inclusive:
                valid = lower <= value <= upper
            else:
                valid = lower < value <= upper
            if not valid:
                raise ValueError(f"{key}超出允许范围")
        if len(set(values)) != len(values):
            raise ValueError(f"{key}参数值不能重复")
        value_lists.append([float(value) for value in values])
    combination_count = math.prod(len(values) for values in value_lists) if value_lists else 1
    if combination_count > 100:
        raise ValueError("参数组合不能超过100组")
    combinations = []
    products = itertools.product(*value_lists) if keys else [()]
    for index, values in enumerate(products, start=1):
        parameters = dict(defaults)
        parameters.update(dict(zip(keys, values)))
        combinations.append({
            "parameter_id": f"p{index:03d}",
            "parameters": parameters,
        })
    return combinations


def _apply_parameters(signals, parameters):
    adjusted = []
    for signal in signals:
        item = dict(signal)
        if parameters.get("basis_risk_buffer_rate") is not None:
            item["basis_risk_buffer_rate"] = parameters["basis_risk_buffer_rate"]
        if parameters.get("funding_haircut") is not None:
            item["funding_haircut"] = parameters["funding_haircut"]
        item["notional_usdt"] = (
            float(item["notional_usdt"]) * parameters["notional_multiplier"]
        )
        adjusted.append(item)
    return adjusted


def _summarize(result):
    return {
        "final_balance": result["final_balance"],
        "net_profit_usdt": result["net_profit_usdt"],
        "return_percent": result["return_percent"],
        "max_drawdown_percent": result["max_drawdown_percent"],
        "closed_trades": result["closed_trades"],
        "winning_trades": sum(
            1 for trade in result["trades"] if trade["net_pnl_usdt"] > 0
        ),
        "skipped_signals": result["skipped_signals"],
        "win_rate_percent": result["win_rate_percent"],
    }


def run_funding_arbitrage_walk_forward_sensitivity(
    signals,
    parameter_grid=None,
    *,
    initial_balance=200.0,
    fee_rate=0.001,
    slippage_rate=0.0005,
    max_notional_percent=0.5,
    max_leg_mismatch_percent=0.01,
    train_signal_count=20,
    test_signal_count=10,
    step_signal_count=None,
    candidate_universe_snapshot=None,
    candidate_universe_ids=None,
    candidate_universe_dataset_sha256=None,
    require_candidate_universe=False,
):
    """对参数网格执行滚动训练/样本外窗口评估，不自动挑选参数。

    每个fold的训练集与测试集分别从相同初始模拟余额开始，避免训练收益
    或训练期账户状态泄漏到样本外测试。step小于test窗口时会产生重叠测试折，
    汇总结果因此是fold observations，不是去重后的独立信号数。
    """
    if not isinstance(signals, list) or not signals:
        raise ValueError("signals必须是非空列表")
    if (
        isinstance(train_signal_count, bool)
        or not isinstance(train_signal_count, int)
        or not 1 <= train_signal_count <= 5_000
    ):
        raise ValueError("train_signal_count必须在1到5000之间")
    if (
        isinstance(test_signal_count, bool)
        or not isinstance(test_signal_count, int)
        or not 1 <= test_signal_count <= 1_000
    ):
        raise ValueError("test_signal_count必须在1到1000之间")
    if step_signal_count is None:
        step_signal_count = test_signal_count
    if (
        isinstance(step_signal_count, bool)
        or not isinstance(step_signal_count, int)
        or not 1 <= step_signal_count <= 1_000
    ):
        raise ValueError("step_signal_count必须在1到1000之间")
    if len(signals) > 10_000:
        raise ValueError("signals不能超过10000条")
    if not isinstance(require_candidate_universe, bool):
        raise ValueError("require_candidate_universe必须是布尔值")

    universe_inputs = (
        candidate_universe_snapshot is not None,
        candidate_universe_ids is not None,
        candidate_universe_dataset_sha256 is not None,
    )
    if any(universe_inputs) and not all(universe_inputs):
        raise ValueError("候选池快照、候选ID和数据集哈希必须同时提供")
    candidate_universe_validation = None
    signal_symbols = sorted({
        item.get("symbol", "").strip().upper()
        for item in signals
        if isinstance(item, dict) and isinstance(item.get("symbol"), str)
        and item.get("symbol", "").strip()
    })
    if all(universe_inputs):
        if (
            not isinstance(candidate_universe_ids, (list, tuple, set))
            or not 1 <= len(candidate_universe_ids) <= 10_000
        ):
            raise ValueError("candidate_universe_ids必须包含1到10000个候选")
        candidate_universe_validation = validate_candidate_universe(
            candidate_universe_snapshot,
            candidate_universe_ids,
            dataset_sha256=candidate_universe_dataset_sha256,
        )
        if any(
            item != item.strip().upper()
            for item in candidate_universe_ids
        ):
            raise ValueError("候选交易对ID必须使用规范化大写格式")
        if not set(signal_symbols).issubset(set(candidate_universe_ids)):
            raise ValueError("信号交易对不属于冻结候选池")
    elif require_candidate_universe:
        raise ValueError("该研究运行要求提供冻结候选池快照")

    # 先用原始参数验证完整信号时间顺序、结算事件和双腿持仓区间。
    run_funding_arbitrage_backtest(
        signals,
        initial_balance=initial_balance,
        fee_rate=fee_rate,
        slippage_rate=slippage_rate,
        max_notional_percent=max_notional_percent,
        max_leg_mismatch_percent=max_leg_mismatch_percent,
    )
    defaults = {
        "basis_risk_buffer_rate": None,
        "funding_haircut": None,
        "fee_rate": float(fee_rate),
        "slippage_rate": float(slippage_rate),
        "max_notional_percent": float(max_notional_percent),
        "max_leg_mismatch_percent": float(max_leg_mismatch_percent),
        "notional_multiplier": 1.0,
    }
    combinations = _parameter_combinations(parameter_grid, defaults)

    windows = []
    start = 0
    while start + train_signal_count + test_signal_count <= len(signals):
        train_start = start
        train_end = train_start + train_signal_count
        test_start = train_end
        test_end = test_start + test_signal_count
        windows.append({
            "fold": len(windows) + 1,
            "train_start_index": train_start,
            "train_end_index": train_end,
            "test_start_index": test_start,
            "test_end_index": test_end,
        })
        start += step_signal_count
        if len(windows) > 100:
            raise ValueError("Walk-forward折数不能超过100")

    if not windows:
        raise ValueError("信号数量不足以形成一个训练/样本外测试窗口")
    if len(combinations) * len(windows) > 2_000:
        raise ValueError("参数组合与Walk-forward折数乘积不能超过2000组评估")

    fold_results = []
    summary_rows = []
    for combination in combinations:
        parameters = combination["parameters"]
        adjusted = _apply_parameters(signals, parameters)
        for window in windows:
            train_signals = adjusted[
                window["train_start_index"]:window["train_end_index"]
            ]
            test_signals = adjusted[
                window["test_start_index"]:window["test_end_index"]
            ]
            train_result = run_funding_arbitrage_backtest(
                train_signals,
                initial_balance=initial_balance,
                fee_rate=parameters["fee_rate"],
                slippage_rate=parameters["slippage_rate"],
                max_notional_percent=parameters["max_notional_percent"],
                max_leg_mismatch_percent=parameters["max_leg_mismatch_percent"],
            )
            test_result = run_funding_arbitrage_backtest(
                test_signals,
                initial_balance=initial_balance,
                fee_rate=parameters["fee_rate"],
                slippage_rate=parameters["slippage_rate"],
                max_notional_percent=parameters["max_notional_percent"],
                max_leg_mismatch_percent=parameters["max_leg_mismatch_percent"],
            )
            fold_results.append({
                "parameter_id": combination["parameter_id"],
                "parameters": parameters,
                **window,
                "train": _summarize(train_result),
                "out_of_sample": _summarize(test_result),
            })

    for combination in combinations:
        rows = [
            item for item in fold_results
            if item["parameter_id"] == combination["parameter_id"]
        ]
        test_returns = [item["out_of_sample"]["return_percent"] for item in rows]
        test_drawdowns = [
            item["out_of_sample"]["max_drawdown_percent"] for item in rows
        ]
        total_trades = sum(
            item["out_of_sample"]["closed_trades"] for item in rows
        )
        total_wins = sum(
            item["out_of_sample"]["winning_trades"] for item in rows
        )
        try:
            mean_return = math.fsum(test_returns) / len(test_returns)
            return_stddev = statistics.pstdev(test_returns)
            total_out_of_sample_net = math.fsum(
                item["out_of_sample"]["net_profit_usdt"] for item in rows
            )
        except (ArithmeticError, ValueError, OverflowError):
            raise ValueError("样本外汇总统计计算异常") from None
        if not all(math.isfinite(value) for value in (
            mean_return, return_stddev, total_out_of_sample_net,
        )):
            raise ValueError("样本外汇总统计结果无效")
        summary_rows.append({
            "parameter_id": combination["parameter_id"],
            "parameters": combination["parameters"],
            "fold_count": len(rows),
            "mean_out_of_sample_return_percent": round(mean_return, 8),
            "median_out_of_sample_return_percent": round(
                statistics.median(test_returns), 8
            ),
            "return_standard_deviation_percent": round(return_stddev, 8),
            "worst_out_of_sample_drawdown_percent": round(
                max(test_drawdowns), 8
            ),
            "total_out_of_sample_trades": total_trades,
            "weighted_out_of_sample_win_rate_percent": round(
                total_wins / total_trades * 100, 8
            ) if total_trades else 0.0,
            "total_out_of_sample_net_profit_usdt": round(
                total_out_of_sample_net, 8
            ),
        })

    return {
        "status": "success",
        "mode": "funding_arbitrage_walk_forward_sensitivity",
        "initial_balance_per_window": float(initial_balance),
        "signal_count": len(signals),
        "train_signal_count": train_signal_count,
        "test_signal_count": test_signal_count,
        "step_signal_count": step_signal_count,
        "fold_count": len(windows),
        "overlapping_test_windows": step_signal_count < test_signal_count,
        "aggregation_scope": "walk_forward_fold_observations",
        "parameter_count": len(combinations),
        "fold_results": fold_results,
        "parameter_summaries": summary_rows,
        "candidate_universe": {
            "status": "validated" if candidate_universe_validation else "not_provided",
            "validation": candidate_universe_validation,
            "snapshot": candidate_universe_snapshot,
            "signal_symbols": signal_symbols,
            "survivorship_bias_corrected": False,
        },
        "automatic_parameter_selection": False,
        "deployment_authorized": False,
        "warning": (
            "训练窗口和样本外窗口独立从相同初始余额回测；参数汇总仅用于敏感性分析，"
            "不自动选择最优参数。若测试窗口重叠，同一信号可能出现在多个fold中。"
            "结果仍依赖调用方提供的历史预测快照和实际结算事件，不覆盖完整订单簿队列、"
            "真实分档保证金、强平和借币召回模型。"
            + (
                " 本次未提供冻结候选池，不能据此声称控制幸存者偏差。"
                if candidate_universe_validation is None
                else " 冻结候选池已校验，但仍不能证明上游候选全集包含全部退市/失活资产。"
            )
        ),
    }
