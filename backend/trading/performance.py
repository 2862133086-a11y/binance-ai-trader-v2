"""模拟交易绩效统计模块。

统计胜率、盈亏、盈亏比和最大回撤。
所有盈亏均使用扣除手续费后的 net_pnl。
"""

import math


def _valid_number(value):
    """检查是否为有限数字，拒绝 bool 和无法转换的极大整数。"""

    if isinstance(value, bool):
        return False

    if not isinstance(value, (int, float)):
        return False

    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


def _safe_sum(values, description):
    """安全求和，统一处理计算溢出。"""

    try:
        result = math.fsum(values)
    except (OverflowError, ValueError):
        raise ValueError(
            f"{description}计算结果无效"
        ) from None

    if not math.isfinite(result):
        raise ValueError(f"{description}计算结果无效")

    return result


def calculate_performance(trades):
    """统计模拟交易绩效。"""

    if not isinstance(trades, list):
        raise ValueError("交易记录必须是列表")

    if not trades:
        return {
            "total_trades": 0,
            "winning_trades": 0,
            "losing_trades": 0,
            "breakeven_trades": 0,
            "win_rate": 0,
            "total_profit": 0,
            "total_loss": 0,
            "net_profit": 0,
            "average_profit": 0,
            "average_loss": 0,
            "profit_factor": 0,
            "max_drawdown": 0,
            "max_drawdown_percent": 0,
        }

    profits = []
    losses = []
    pnl_values = []
    balances = []

    breakeven_trades = 0
    balance_presence = []

    for index, trade in enumerate(trades):
        if not isinstance(trade, dict):
            raise ValueError(
                f"第 {index + 1} 笔交易记录格式错误"
            )

        pnl = trade.get("net_pnl")

        if not _valid_number(pnl):
            raise ValueError(
                f"第 {index + 1} 笔交易的净盈亏无效"
            )

        pnl = float(pnl)
        pnl_values.append(pnl)

        if pnl > 0:
            profits.append(pnl)
        elif pnl < 0:
            losses.append(pnl)
        else:
            breakeven_trades += 1

        balance = trade.get("balance")
        balance_presence.append(balance is not None)

        if balance is not None:
            if not _valid_number(balance) or balance < 0:
                raise ValueError("交易记录中的账户余额无效")

            balances.append(float(balance))

    # 余额必须全部提供，或者全部不提供。
    if any(balance_presence) and not all(balance_presence):
        raise ValueError("交易记录中的账户余额必须完整")

    total_trades = len(trades)
    winning_trades = len(profits)
    losing_trades = len(losses)

    total_profit = _safe_sum(
        profits,
        "总盈利",
    )

    total_loss = abs(
        _safe_sum(losses, "总亏损")
    )

    net_profit = total_profit - total_loss

    if not math.isfinite(net_profit):
        raise ValueError("净利润计算结果无效")

    win_rate = winning_trades / total_trades * 100

    average_profit = (
        total_profit / winning_trades
        if winning_trades else 0
    )

    average_loss = (
        -total_loss / losing_trades
        if losing_trades else 0
    )

    if total_loss > 0:
        profit_factor = total_profit / total_loss
    elif total_profit > 0:
        profit_factor = "infinity"
    else:
        profit_factor = 0

    if isinstance(profit_factor, float) and not math.isfinite(
        profit_factor
    ):
        raise ValueError("盈亏比计算结果无效")

    # 只有完整账户余额记录才能计算真实账户回撤。
    if balances:
        peak_balance = balances[0]
        max_drawdown = 0
        max_drawdown_percent = 0

        for balance in balances:
            peak_balance = max(peak_balance, balance)

            drawdown = peak_balance - balance

            drawdown_percent = (
                drawdown / peak_balance * 100
                if peak_balance > 0 else 0
            )

            if not math.isfinite(drawdown_percent):
                raise ValueError("最大回撤百分比计算结果无效")

            max_drawdown = max(max_drawdown, drawdown)
            max_drawdown_percent = max(
                max_drawdown_percent,
                drawdown_percent,
            )

    else:
        # 没有账户余额时，只统计累计盈亏的回撤金额，
        # 不伪造账户权益百分比回撤。
        cumulative_profit = 0
        peak_profit = 0
        max_drawdown = 0

        for pnl in pnl_values:
            cumulative_profit += pnl

            if not math.isfinite(cumulative_profit):
                raise ValueError("累计盈亏计算结果无效")

            peak_profit = max(peak_profit, cumulative_profit)

            drawdown = peak_profit - cumulative_profit

            if not math.isfinite(drawdown):
                raise ValueError("最大回撤计算结果无效")

            max_drawdown = max(max_drawdown, drawdown)

        max_drawdown_percent = None

    results = {
        "total_trades": total_trades,
        "winning_trades": winning_trades,
        "losing_trades": losing_trades,
        "breakeven_trades": breakeven_trades,
        "win_rate": round(win_rate, 2),
        "total_profit": round(total_profit, 4),
        "total_loss": round(total_loss, 4),
        "net_profit": round(net_profit, 4),
        "average_profit": round(average_profit, 4),
        "average_loss": round(average_loss, 4),
        "profit_factor": (
            round(profit_factor, 4)
            if isinstance(profit_factor, (int, float))
            else profit_factor
        ),
        "max_drawdown": round(max_drawdown, 4),
        "max_drawdown_percent": (
            round(max_drawdown_percent, 8)
            if max_drawdown_percent is not None
            else None
        ),
    }

    # 检查最终输出，避免返回无效数值。
    for key, value in results.items():
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"{key}计算结果无效")

    return results
