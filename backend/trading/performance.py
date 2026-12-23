
"""模拟交易绩效统计模块。

统计胜率、盈亏、盈亏比、平均盈亏和最大回撤。
所有盈亏均使用扣除手续费后的 net_pnl。
"""

import math


def _valid_number(value):
    """检查是否为有限数字，拒绝 bool。"""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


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
    breakeven_trades = 0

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

        if pnl > 0:
            profits.append(float(pnl))

        elif pnl < 0:
            losses.append(abs(float(pnl)))

        else:
            breakeven_trades += 1

    total_trades = len(trades)

    winning_trades = len(profits)
    losing_trades = len(losses)

    total_profit = sum(profits)
    total_loss = sum(losses)

    net_profit = total_profit - total_loss

    win_rate = winning_trades / total_trades * 100

    average_profit = (
        total_profit / winning_trades
        if winning_trades else 0
    )

    average_loss = (
        total_loss / losing_trades
        if losing_trades else 0
    )

    # 盈亏因子
    if total_loss > 0:
        profit_factor = total_profit / total_loss

    elif total_profit > 0:
        profit_factor = "infinity"

    else:
        profit_factor = 0

    # 根据每笔净盈亏重建资金曲线
    # 使用累计盈亏计算回撤，不依赖外部账户余额
    cumulative_profit = 0
    peak_profit = 0
    max_drawdown = 0

    # 资金比例回撤需要初始资金。
    # 如果交易记录包含 balance，则优先使用实际余额。
    balances = []

    for trade in trades:
        balance = trade.get("balance")

        if balance is not None:
            if not _valid_number(balance) or balance < 0:
                raise ValueError("交易记录中的账户余额无效")

            balances.append(float(balance))

    if len(balances) == total_trades:
        peak_balance = balances[0]
        max_drawdown_amount = 0
        max_drawdown_percent = 0

        for balance in balances:
            peak_balance = max(peak_balance, balance)

            drawdown = peak_balance - balance

            if peak_balance > 0:
                drawdown_percent = (
                    drawdown / peak_balance * 100
                )
            else:
                drawdown_percent = 0

            max_drawdown_amount = max(
                max_drawdown_amount,
                drawdown,
            )

            max_drawdown_percent = max(
                max_drawdown_percent,
                drawdown_percent,
            )

        max_drawdown = max_drawdown_amount

    else:
        for pnl in [float(t["net_pnl"]) for t in trades]:
            cumulative_profit += pnl
            peak_profit = max(peak_profit, cumulative_profit)

            drawdown = peak_profit - cumulative_profit

            max_drawdown = max(
                max_drawdown,
                drawdown,
            )

        max_drawdown_percent = None

    return {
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
            round(max_drawdown_percent, 4)
            if max_drawdown_percent is not None
            else None
        ),
    }
