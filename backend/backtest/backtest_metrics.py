
"""历史回测绩效与风险统计模块。"""

import math


def _valid_number(value):
    """检查是否为有限数字，拒绝 bool。"""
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
            raise ValueError("累计数值出现无效结果")

    return total


def calculate_max_drawdown(equity_curve, allow_negative=False):
    """计算最大资金回撤率，返回百分比。

    负净值仅供明确标记破产的研究回测使用；普通资金曲线默认拒绝。
    """
    if not isinstance(allow_negative, bool):
        raise ValueError("allow_negative必须是布尔值")

    if not isinstance(equity_curve, list):
        raise ValueError("资金曲线必须是列表")

    if not equity_curve:
        return 0.0

    values = []

    for value in equity_curve:
        if not _valid_number(value):
            raise ValueError("资金曲线包含无效数字")

        value = float(value)

        if value < 0 and not allow_negative:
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

    bankrupt = result.get("bankrupt", False)
    if not isinstance(bankrupt, bool):
        raise ValueError("bankrupt标记必须是布尔值")

    profits = []
    losses = []
    gross_profits = []
    gross_losses = []
    fees_list = []

    breakeven_trades = 0

    max_consecutive_losses = 0
    current_consecutive_losses = 0
    losing_streaks = []

    max_consecutive_wins = 0
    current_consecutive_wins = 0
    winning_streaks = []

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
            or (balance < 0 and not bankrupt)
        ):
            raise ValueError(
                f"第{index + 1}笔交易账户余额无效"
            )

        gross_pnl = trade.get("gross_pnl", pnl)
        fees = trade.get("fees", 0)

        if not _valid_number(gross_pnl):
            raise ValueError(
                f"第{index + 1}笔交易毛盈亏无效"
            )

        if not _valid_number(fees):
            raise ValueError(
                f"第{index + 1}笔交易手续费无效"
            )

        pnl = float(pnl)
        balance = float(balance)
        gross_pnl = float(gross_pnl)
        fees = float(fees)

        if fees < 0:
            raise ValueError(
                f"第{index + 1}笔交易手续费不能为负数"
            )

        has_entry_fee = "entry_fee" in trade
        has_exit_fee = "exit_fee" in trade

        if has_entry_fee != has_exit_fee:
            raise ValueError(
                f"第{index + 1}笔交易手续费明细不完整"
            )

        if has_entry_fee:
            entry_fee = trade["entry_fee"]
            exit_fee = trade["exit_fee"]

            if (
                not _valid_number(entry_fee)
                or not _valid_number(exit_fee)
            ):
                raise ValueError(
                    f"第{index + 1}笔交易手续费明细无效"
                )

            entry_fee = float(entry_fee)
            exit_fee = float(exit_fee)

            if entry_fee < 0 or exit_fee < 0:
                raise ValueError(
                    f"第{index + 1}笔交易手续费明细不能为负数"
                )

            component_fees = entry_fee + exit_fee

            if (
                not math.isfinite(component_fees)
                or not math.isclose(
                    component_fees,
                    fees,
                    rel_tol=1e-8,
                    abs_tol=1e-7,
                )
            ):
                raise ValueError(
                    f"第{index + 1}笔交易手续费明细与总手续费不一致"
                )

        if not math.isclose(
            gross_pnl - fees,
            pnl,
            rel_tol=1e-8,
            abs_tol=1e-7,
        ):
            raise ValueError(
                f"第{index + 1}笔交易毛盈亏、手续费与净盈亏不一致"
            )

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

            if current_consecutive_losses > 0:
                losing_streaks.append(
                    current_consecutive_losses
                )

            current_consecutive_losses = 0
            current_consecutive_wins += 1

            max_consecutive_wins = max(
                max_consecutive_wins,
                current_consecutive_wins,
            )

        elif pnl < 0:
            losses.append(abs(pnl))
            current_consecutive_losses += 1

            max_consecutive_losses = max(
                max_consecutive_losses,
                current_consecutive_losses,
            )

            if current_consecutive_wins > 0:
                winning_streaks.append(
                    current_consecutive_wins
                )
                current_consecutive_wins = 0

        else:
            breakeven_trades += 1

            if current_consecutive_losses > 0:
                losing_streaks.append(
                    current_consecutive_losses
                )

            current_consecutive_losses = 0

            if current_consecutive_wins > 0:
                winning_streaks.append(
                    current_consecutive_wins
                )
                current_consecutive_wins = 0

        if gross_pnl > 0:
            gross_profits.append(gross_pnl)

        elif gross_pnl < 0:
            gross_losses.append(abs(gross_pnl))

        fees_list.append(fees)

        previous_balance = balance
        trade_equity_curve.append(balance)

    if current_consecutive_wins > 0:
        winning_streaks.append(current_consecutive_wins)

    if current_consecutive_losses > 0:
        losing_streaks.append(current_consecutive_losses)

    total_trades = len(trades)
    winning_trades = len(profits)
    losing_trades = len(losses)

    total_profit = _safe_sum(profits)
    total_loss = _safe_sum(losses)
    net_profit = total_profit - total_loss

    total_gross_profit = _safe_sum(gross_profits)
    total_gross_loss = _safe_sum(gross_losses)
    total_fees = _safe_sum(fees_list)

    if not math.isfinite(net_profit):
        raise ValueError("净利润计算出现无效数值")

    total_return = net_profit / initial_balance * 100

    if not math.isfinite(total_return):
        raise ValueError("总收益率计算出现无效数值")

    fee_to_gross_profit_ratio = (
        total_fees / total_gross_profit * 100
        if total_gross_profit > 0
        else 0
    )

    if not math.isfinite(fee_to_gross_profit_ratio):
        raise ValueError(
            "手续费与毛盈利比例计算出现无效数值"
        )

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

    expectancy = (
        net_profit / total_trades
        if total_trades else 0
    )

    max_single_profit = max(profits, default=0)
    max_single_loss = max(losses, default=0)

    average_consecutive_wins = (
        sum(winning_streaks) / len(winning_streaks)
        if winning_streaks else 0
    )

    average_consecutive_losses = (
        sum(losing_streaks) / len(losing_streaks)
        if losing_streaks else 0
    )

    if average_loss > 0:
        average_win_loss_ratio = (
            average_profit / average_loss
            if average_profit > 0 else 0
        )
    elif average_profit > 0:
        average_win_loss_ratio = "infinity"
    else:
        average_win_loss_ratio = 0

    if total_loss > 0:
        profit_factor = total_profit / total_loss
    elif total_profit > 0:
        profit_factor = "infinity"
    else:
        profit_factor = 0

    # 检查平均盈亏比和盈利因子是否发生浮点溢出。
    if (
        isinstance(average_win_loss_ratio, (int, float))
        and not math.isfinite(average_win_loss_ratio)
    ):
        raise ValueError("平均盈亏比计算出现无效数值")

    if (
        isinstance(profit_factor, (int, float))
        and not math.isfinite(profit_factor)
    ):
        raise ValueError("盈利因子计算出现无效数值")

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
        equity_curve,
        allow_negative=bankrupt,
    )

    # 无论是否提供 final_balance，都检查资金曲线最终余额。
    if not _valid_number(equity_curve[-1]):
        raise ValueError("资金曲线最终余额无效")

    if not math.isclose(
        float(equity_curve[-1]),
        previous_balance,
        rel_tol=1e-8,
        abs_tol=1e-7,
    ):
        raise ValueError("资金曲线最终余额与交易记录不一致")

    final_balance = result.get("final_balance")

    if final_balance is not None:

        if (
            not _valid_number(final_balance)
            or (final_balance < 0 and not bankrupt)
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

        if bankrupt != (float(final_balance) <= 0):
            raise ValueError("破产标记与最终账户余额不一致")

    return {
        "bankrupt": bankrupt,
        "total_trades": total_trades,
        "winning_trades": winning_trades,
        "losing_trades": losing_trades,
        "breakeven_trades": breakeven_trades,
        "win_rate": round(win_rate, 2),
        "total_profit": round(total_profit, 4),
        "total_loss": round(total_loss, 4),
        "net_profit": round(net_profit, 4),
        "total_return": round(total_return, 4),
        "total_gross_profit": round(total_gross_profit, 4),
        "total_gross_loss": round(total_gross_loss, 4),
        "total_fees": round(total_fees, 4),
        "fee_to_gross_profit_ratio": round(
            fee_to_gross_profit_ratio, 4
        ),
        "max_consecutive_losses": max_consecutive_losses,
        "current_consecutive_losses": current_consecutive_losses,
        "average_consecutive_losses": average_consecutive_losses,
        "expectancy": expectancy,
        "max_single_profit": round(max_single_profit, 4),
        "max_single_loss": round(max_single_loss, 4),
        "max_consecutive_wins": max_consecutive_wins,
        "average_consecutive_wins": average_consecutive_wins,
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
