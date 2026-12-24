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
    block_size=5,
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
    if method not in ("bootstrap", "shuffle", "block_bootstrap"):
        raise ValueError("method必须是bootstrap、shuffle或block_bootstrap")
    if (
        isinstance(block_size, bool)
        or not isinstance(block_size, int)
        or block_size <= 0
    ):
        raise ValueError("block_size必须是正整数")
    if method == "block_bootstrap" and block_size > len(trade_returns):
        raise ValueError("block_bootstrap的block_size不能超过样本数量")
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
        if method == "bootstrap":
            sequence = [rng.choice(returns) for _ in returns]
        elif method == "shuffle":
            sequence = rng.sample(returns, len(returns))
        else:
            sequence = []
            while len(sequence) < len(returns):
                start = rng.randrange(len(returns))
                sequence.extend(
                    returns[(start + offset) % len(returns)]
                    for offset in range(block_size)
                )
            sequence = sequence[:len(returns)]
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


def extract_trade_returns(backtest_result):
    """从BacktestEngine结果提取逐笔账户净收益率，供Monte Carlo直接使用。

    每笔收益率以该笔交易前的账户余额为分母，必须使用净盈亏，
    因此手续费和滑点已通过回测净盈亏反映。交易余额链不一致时拒绝。
    """
    if not isinstance(backtest_result, dict):
        raise ValueError("backtest_result必须是字典")
    initial = backtest_result.get("initial_balance")
    trades = backtest_result.get("trades")
    if not _valid_number(initial) or initial <= 0:
        raise ValueError("回测初始资金无效")
    if not isinstance(trades, list):
        raise ValueError("回测交易记录必须是列表")

    previous_balance = float(initial)
    returns = []
    bankrupt_seen = False

    for index, trade in enumerate(trades):
        if not isinstance(trade, dict):
            raise ValueError(f"第{index + 1}笔交易记录格式无效")
        pnl = trade.get("net_pnl")
        balance = trade.get("balance")
        gross = trade.get("gross_pnl")
        fees = trade.get("fees")
        bankrupt = trade.get("bankrupt", False)

        if not all(_valid_number(v) for v in (pnl, balance, gross, fees)):
            raise ValueError(f"第{index + 1}笔交易盈亏或余额无效")
        if fees < 0 or not isinstance(bankrupt, bool):
            raise ValueError(f"第{index + 1}笔交易费用或破产标记无效")
        if bankrupt_seen:
            raise ValueError("账户破产后不应再有后续交易")
        if previous_balance <= 0:
            raise ValueError("交易前账户余额必须大于零")
        if not math.isclose(
            float(gross) - float(fees),
            float(pnl),
            rel_tol=1e-8,
            abs_tol=1e-7,
        ):
            raise ValueError(f"第{index + 1}笔交易净盈亏与费用不一致")
        expected_balance = previous_balance + float(pnl)
        if not math.isfinite(expected_balance) or not math.isclose(
            float(balance),
            expected_balance,
            rel_tol=1e-8,
            abs_tol=1e-7,
        ):
            raise ValueError(f"第{index + 1}笔交易余额链不一致")
        if bankrupt != (float(balance) <= 0):
            raise ValueError(f"第{index + 1}笔交易破产标记不一致")

        returns.append(float(pnl) / previous_balance)
        previous_balance = float(balance)
        bankrupt_seen = bankrupt

    final_balance = backtest_result.get("final_balance")
    if final_balance is not None:
        if not _valid_number(final_balance) or not math.isclose(
            float(final_balance),
            previous_balance,
            rel_tol=1e-8,
            abs_tol=1e-7,
        ):
            raise ValueError("回测最终余额与交易记录不一致")

    return returns
