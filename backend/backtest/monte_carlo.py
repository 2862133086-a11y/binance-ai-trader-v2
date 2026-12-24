"""交易收益序列的 Bootstrap / 顺序扰动压力测试。

本模块只评估给定交易收益序列在重采样或顺序变化下的风险敏感性，
不生成策略信号，也不证明未来收益分布与历史样本相同。
"""

import math
import random


def _valid_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _percentile(values, percentile):
    """线性插值分位数；输入必须非空且已排序。"""
    if len(values) == 1:
        return values[0]
    position = (len(values) - 1) * percentile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return values[lower]
    weight = position - lower
    return values[lower] * (1 - weight) + values[upper] * weight


def run_monte_carlo(
    trade_returns,
    initial_balance=200.0,
    simulations=2000,
    method="bootstrap",
    seed=42,
):
    """对历史单笔净收益率执行 Bootstrap 或不放回顺序扰动。

    trade_returns 使用小数表示，例如 0.02 表示 +2%，-0.01 表示 -1%。
    每轮模拟复用与原样本相同的交易次数，并按权益复利更新。
    """
    if not isinstance(trade_returns, list) or not trade_returns:
        raise ValueError("trade_returns必须是非空列表")
    if len(trade_returns) > 10000:
        raise ValueError("交易样本数量不能超过10000")
    if not _valid_number(initial_balance) or initial_balance <= 0:
        raise ValueError("initial_balance必须是有限正数")
    if isinstance(simulations, bool) or not isinstance(simulations, int):
        raise ValueError("simulations必须是整数")
    if not 100 <= simulations <= 100000:
        raise ValueError("simulations必须在100到100000之间")
    if method not in ("bootstrap", "shuffle"):
        raise ValueError("method必须是bootstrap或shuffle")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed必须是整数")
    if not all(_valid_number(value) for value in trade_returns):
        raise ValueError("交易收益率必须是有限数字")

    returns = [float(value) for value in trade_returns]
    rng = random.Random(seed)
    final_balances = []
    max_drawdowns = []
    bankrupt_count = 0

    for _ in range(simulations):
        sequence = (
            [rng.choice(returns) for _ in returns]
            if method == "bootstrap"
            else rng.sample(returns, len(returns))
        )
        equity = float(initial_balance)
        peak = equity
        max_drawdown = 0.0
        bankrupt = False

        for trade_return in sequence:
            equity *= 1.0 + trade_return
            if not math.isfinite(equity):
                raise ValueError("模拟净值发生数值溢出")
            if equity <= 0:
                equity = min(equity, 0.0)
                bankrupt = True
                max_drawdown = 1.0
                break
            peak = max(peak, equity)
            max_drawdown = max(max_drawdown, (peak - equity) / peak)

        final_balances.append(equity)
        max_drawdowns.append(max_drawdown * 100)
        bankrupt_count += int(bankrupt)

    final_sorted = sorted(final_balances)
    drawdown_sorted = sorted(max_drawdowns)
    mean_final = math.fsum(final_balances) / simulations
    if not math.isfinite(mean_final):
        raise ValueError("模拟均值发生数值溢出")

    return {
        "method": method,
        "seed": seed,
        "simulations": simulations,
        "sample_trades": len(returns),
        "initial_balance": float(initial_balance),
        "bankruptcy_probability": round(bankrupt_count / simulations * 100, 4),
        "mean_final_balance": round(mean_final, 8),
        "median_final_balance": round(_percentile(final_sorted, 0.50), 8),
        "p05_final_balance": round(_percentile(final_sorted, 0.05), 8),
        "p95_final_balance": round(_percentile(final_sorted, 0.95), 8),
        "median_max_drawdown": round(_percentile(drawdown_sorted, 0.50), 4),
        "p95_max_drawdown": round(_percentile(drawdown_sorted, 0.95), 4),
    }
