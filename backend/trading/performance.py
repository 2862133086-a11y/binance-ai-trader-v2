"""模拟交易绩效统计模块。"""


def calculate_performance(trades):
    """统计交易胜率、盈亏和盈亏比。"""

    if not isinstance(trades, list):
        raise ValueError("交易记录必须是列表")

    if not trades:
        return {
            "total_trades": 0,
            "winning_trades": 0,
            "losing_trades": 0,
            "win_rate": 0,
            "total_profit": 0,
            "total_loss": 0,
            "net_profit": 0,
            "profit_factor": 0,
        }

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

    winning_trades = len(profits)
    losing_trades = len(losses)

    win_rate = winning_trades / len(trades) * 100

    if total_loss > 0:
        profit_factor = total_profit / total_loss
    elif total_profit > 0:
        profit_factor = float("inf")
    else:
        profit_factor = 0

    return {
        "total_trades": len(trades),
        "winning_trades": winning_trades,
        "losing_trades": losing_trades,
        "win_rate": round(win_rate, 2),
        "total_profit": round(total_profit, 4),
        "total_loss": round(total_loss, 4),
        "net_profit": round(total_profit - total_loss, 4),
        "profit_factor": round(profit_factor, 4)
        if profit_factor != float("inf")
        else "infinity",
    }
