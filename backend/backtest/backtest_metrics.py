
"""历史回测绩效与风险统计模块。"""

import math


def _valid_number(value):
    """检查是否为有限数字，拒绝 bool 和溢出数值。"""

    if isinstance(value, bool):
        return False

    if not isinstance(value, (int, float)):
        return False

    try:
        return math.isfinite(float(value))
    except (ValueError, TypeError, OverflowError):
        return False


def _safe_sum(values):
    """安全累计数字，防止累计结果溢出。"""

    total = 0.0

    for value in values:
        total += value

        if not math.isfinite(total):
            raise ValueError("累计盈亏出现无效数值")

    return total


def calculate_max_drawdown(equity_curve):
    """计算最大资金回撤率，返回百分比。"""

    if not isinstance(equity_curve, list):
        raise ValueError("资金曲线必须是列表")

    if not equity_curve:
        return 0.0

    values = []

    for value in equity_curve:

        if not _valid_number(value):
            raise ValueError("资金曲线包含无效数字")

        value = float(value)

        if value < 0:
            raise ValueError("资金曲线不能为负数")

        values.append(value)

    peak = values[0]
    max_drawdown = 0.0

    for value in values:

        peak = max(peak, value)

        if peak > 0:
            drawdown = (peak - value) / peak
            max_drawdown = max(max_drawdown, drawdown)

    return round(max_drawdown * 100, 2)


def calculate_backtest_metrics(result):
    """统计回测结果和风险指标。"""

    if not isinstance(result, dict):
        raise ValueError("回测结果必须是字典")

    trades = result.get("trades", [])

    if not isinstance(trades, list):
        raise ValueError("交易记录格式错误")

    initial_balance = result.get("initial_balance")

    if (
        not _valid_number(initial_balance)
        or initial_balance <= 0
    ):
        raise ValueError("初始账户资金无效")

    initial_balance = float(initial_balance)

    profits = []
    losses = []
    breakeven_trades = 0

    previous_balance = initial_balance
    trade_equity_curve = [initial_balance]

    for index, trade in enumerate(trades):

        if not isinstance(trade, dict):
            raise ValueError(
                f"第{index + 1}笔交易记录格式错误"
            )

        pnl = trade.get("net_pnl")
        balance = trade.get("balance")

        if not _valid_number(pnl):
            raise ValueError(
                f"第{index + 1}笔交易净盈亏无效"
            )

        if (
            not _valid_number(balance)
            or balance < 0
        ):
            raise ValueError(
                f"第{index + 1}笔交易账户余额无效"
            )

        pnl = float(pnl)
        balance = float(balance)

        # 验证每笔交易的余额连续性。
        expected_balance = previous_balance + pnl

        if not math.isfinite(expected_balance):
            raise ValueError("交易余额计算出现溢出")

        if not math.isclose(
            balance,
            expected_balance,
            rel_tol=1e-8,
            abs_tol=1e-7,
        ):
            raise ValueError(
                f"第{index + 1}笔交易余额与净盈亏不一致"
            )

        if pnl > 0:
            profits.append(pnl)

        elif pnl < 0:
            losses.append(abs(pnl))

        else:
            breakeven_trades += 1

        previous_balance = balance
        trade_equity_curve.append(balance)

    total_trades = len(trades)

    winning_trades = len(profits)
    losing_trades = len(losses)

    total_profit = _safe_sum(profits)
    total_loss = _safe_sum(losses)

    net_profit = total_profit - total_loss

    if not math.isfinite(net_profit):
        raise ValueError("净利润计算出现无效数值")

    win_rate = (
        winning_trades / total_trades * 100
        if total_trades else 0
    )

    average_profit = (
        total_profit / winning_trades
        if winning_trades else 0
    )

    average_loss = (
        total_loss / losing_trades
        if losing_trades else 0
    )

    # 平均盈亏比：平均盈利 / 平均亏损。
    if average_loss > 0:
        average_win_loss_ratio = (
            average_profit / average_loss
            if average_profit > 0 else 0
        )
    elif average_profit > 0:
        average_win_loss_ratio = "infinity"
    else:
        average_win_loss_ratio = 0

    # 盈亏因子。
    if total_loss > 0:
        profit_factor = total_profit / total_loss

    elif total_profit > 0:
        profit_factor = "infinity"

    else:
        profit_factor = 0

    # 优先使用逐K线净值曲线。
    equity_curve = result.get("equity_curve")

    if equity_curve is None:
        equity_curve = trade_equity_curve

    if not isinstance(equity_curve, list):
        raise ValueError("资金曲线格式错误")

    if not equity_curve:
        raise ValueError("资金曲线不能为空")

    if not _valid_number(equity_curve[0]):
        raise ValueError("资金曲线初始余额无效")

    if not math.isclose(
        float(equity_curve[0]),
        initial_balance,
        rel_tol=1e-8,
        abs_tol=1e-7,
    ):
        raise ValueError("资金曲线初始余额不一致")

    max_drawdown = calculate_max_drawdown(
        equity_curve
    )

    # 检查最终余额。
    final_balance = result.get("final_balance")

    if final_balance is not None:

        if (
            not _valid_number(final_balance)
            or final_balance < 0
        ):
            raise ValueError("最终账户余额无效")

        if not math.isclose(
            float(final_balance),
            previous_balance,
            rel_tol=1e-8,
            abs_tol=1e-7,
        ):
            raise ValueError("最终余额与交易记录不一致")

        if not math.isclose(
            float(equity_curve[-1]),
            float(final_balance),
            rel_tol=1e-8,
            abs_tol=1e-7,
        ):
            raise ValueError("资金曲线最终余额不一致")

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
        "average_win_loss_ratio": (
            round(average_win_loss_ratio, 4)
            if isinstance(average_win_loss_ratio, (int, float))
            else average_win_loss_ratio
        ),
        "profit_factor": (
            round(profit_factor, 4)
            if isinstance(profit_factor, (int, float))
            else profit_factor
        ),
        "max_drawdown": max_drawdown,
    }
