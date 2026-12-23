"""历史回测风险统计模块。"""


def calculate_max_drawdown(equity_curve):
    """计算最大资金回撤率。"""

    if not equity_curve:
        return 0.0

    peak = float(equity_curve[0])
    max_drawdown = 0.0

    for value in equity_curve:
        value = float(value)

        if value < 0:
            raise ValueError("资金曲线不能为负数")

        peak = max(peak, value)

        if peak > 0:
            drawdown = (peak - value) / peak
            max_drawdown = max(max_drawdown, drawdown)

    return round(max_drawdown * 100, 2)


def calculate_backtest_metrics(result):
    """统计回测结果。"""

    trades = result.get("trades", [])

    if not isinstance(trades, list):
        raise ValueError("交易记录格式错误")

    profits = []
    losses = []

    for trade in trades:
        pnl = float(trade.get("net_pnl", 0))

        if pnl > 0:
            profits.append(pnl)
        elif pnl < 0:
            losses.append(abs(pnl))

    total_profit = sum(profits)
    total_loss = sum(losses)

    total_trades = len(trades)

    win_rate = (
        len(profits) / total_trades * 100
        if total_trades else 0
    )

    profit_factor = (
        total_profit / total_loss
        if total_loss > 0
        else 0
    )

    equity_curve = [
        float(result.get("initial_balance", 0))
    ]

    equity_curve.extend(
        float(trade["balance"])
        for trade in trades
    )

    return {
        "total_trades": total_trades,
        "winning_trades": len(profits),
        "losing_trades": len(losses),
        "win_rate": round(win_rate, 2),
        "net_profit": round(
            total_profit - total_loss, 4
        ),
        "profit_factor": round(profit_factor, 4),
        "max_drawdown": calculate_max_drawdown(
            equity_curve
        ),
    }
