"""模拟交易结构化复盘模块。

只计算可核对的交易事实和风险指标，不推断因果，也不自动修改策略。
输出可作为后续AI复盘和策略实验的数据输入。
"""

import math


def _valid_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _safe_sum(values, label):
    try:
        result = math.fsum(values)
    except (ArithmeticError, ValueError):
        raise ValueError(f"{label}计算异常") from None
    if not math.isfinite(result):
        raise ValueError(f"{label}计算结果无效")
    return result


def review_trade(trade):
    """对一笔已平仓模拟交易进行结构化复盘。"""
    if not isinstance(trade, dict):
        raise ValueError("交易记录必须是字典")

    required_numbers = (
        "quantity",
        "entry_price",
        "entry_reference_price",
        "exit_price",
        "exit_reference_price",
        "stop_loss",
        "gross_pnl",
        "entry_fee",
        "exit_fee",
        "fees",
        "entry_slippage",
        "exit_slippage",
        "net_pnl",
    )
    values = {}
    for field in required_numbers:
        value = trade.get(field)
        if not _valid_number(value):
            raise ValueError(f"交易记录字段{field}无效")
        values[field] = float(value)

    side = trade.get("side")
    symbol = trade.get("symbol")
    reason = trade.get("reason")
    is_altcoin = trade.get("is_altcoin")

    if side not in ("long", "short"):
        raise ValueError("交易方向无效")
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("交易对无效")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("平仓原因无效")
    if not isinstance(is_altcoin, bool):
        raise ValueError("山寨币标记无效")

    if (
        values["quantity"] <= 0
        or values["entry_price"] <= 0
        or values["entry_reference_price"] <= 0
        or values["exit_price"] <= 0
        or values["exit_reference_price"] <= 0
        or values["stop_loss"] <= 0
        or values["entry_fee"] < 0
        or values["exit_fee"] < 0
        or values["fees"] < 0
        or values["entry_slippage"] < 0
        or values["exit_slippage"] < 0
    ):
        raise ValueError("交易记录包含负数或非正价格/数量")

    if (
        not math.isclose(
            values["fees"],
            values["entry_fee"] + values["exit_fee"],
            rel_tol=1e-8,
            abs_tol=1e-7,
        )
        or not math.isclose(
            values["net_pnl"],
            values["gross_pnl"] - values["fees"],
            rel_tol=1e-8,
            abs_tol=1e-7,
        )
    ):
        raise ValueError("交易记录的费用或净盈亏不一致")

    expected_gross_pnl = (
        (values["exit_price"] - values["entry_price"])
        * values["quantity"]
        if side == "long"
        else (
            values["entry_price"] - values["exit_price"]
        ) * values["quantity"]
    )
    expected_entry_slippage = (
        abs(
            values["entry_price"]
            - values["entry_reference_price"]
        ) * values["quantity"]
    )
    expected_exit_slippage = (
        abs(
            values["exit_price"]
            - values["exit_reference_price"]
        ) * values["quantity"]
    )

    if (
        not math.isclose(
            values["gross_pnl"],
            expected_gross_pnl,
            rel_tol=1e-8,
            abs_tol=1e-7,
        )
        or not math.isclose(
            values["entry_slippage"],
            expected_entry_slippage,
            rel_tol=1e-8,
            abs_tol=1e-7,
        )
        or not math.isclose(
            values["exit_slippage"],
            expected_exit_slippage,
            rel_tol=1e-8,
            abs_tol=1e-7,
        )
    ):
        raise ValueError("交易记录的成交盈亏或滑点与价格不一致")

    if (
        side == "long"
        and (
            values["entry_price"] < values["entry_reference_price"]
            or values["exit_price"] > values["exit_reference_price"]
            or values["stop_loss"] >= values["entry_price"]
        )
    ) or (
        side == "short"
        and (
            values["entry_price"] > values["entry_reference_price"]
            or values["exit_price"] < values["exit_reference_price"]
            or values["stop_loss"] <= values["entry_price"]
        )
    ):
        raise ValueError("交易记录的方向与成交价格关系不一致")

    take_profit = trade.get("take_profit")
    if take_profit is not None:
        if not _valid_number(take_profit) or take_profit <= 0:
            raise ValueError("止盈目标无效")
        if (
            side == "long" and take_profit <= values["entry_price"]
        ) or (
            side == "short" and take_profit >= values["entry_price"]
        ):
            raise ValueError("止盈目标方向与交易方向不一致")

    if reason.strip() == "take_profit":
        if take_profit is None:
            raise ValueError("止盈平仓记录缺少止盈目标")
        if (
            side == "long"
            and values["exit_reference_price"] < take_profit
        ) or (
            side == "short"
            and values["exit_reference_price"] > take_profit
        ):
            raise ValueError("止盈平仓价格未触及止盈目标")

    if reason.strip() == "stop_loss":
        if (
            side == "long"
            and values["exit_reference_price"] > values["stop_loss"]
        ) or (
            side == "short"
            and values["exit_reference_price"] < values["stop_loss"]
        ):
            raise ValueError("止损平仓价格未触及止损目标")

    entry_notional = (
        values["entry_price"] * values["quantity"]
    )
    exit_notional = (
        values["exit_price"] * values["quantity"]
    )
    entry_reference_notional = (
        values["entry_reference_price"] * values["quantity"]
    )
    stop_slippage_rate = (
        values["entry_slippage"] / entry_reference_notional
    )
    exit_fee_rate = (
        values["exit_fee"] / exit_notional
    )
    expected_entry_fee = entry_notional * exit_fee_rate
    if not math.isclose(
        values["entry_fee"],
        expected_entry_fee,
        rel_tol=1e-8,
        abs_tol=1e-7,
    ):
        raise ValueError("开平仓手续费率不一致")

    if not all(
        math.isfinite(value)
        for value in (
            entry_notional,
            exit_notional,
            entry_reference_notional,
            stop_slippage_rate,
            exit_fee_rate,
        )
    ):
        raise ValueError("交易复盘的名义金额或成本率溢出")

    if side == "long":
        stop_execution_price = (
            values["stop_loss"] * (1 - stop_slippage_rate)
        )
        stop_distance = (
            values["entry_price"] - stop_execution_price
        )
    else:
        stop_execution_price = (
            values["stop_loss"] * (1 + stop_slippage_rate)
        )
        stop_distance = (
            stop_execution_price - values["entry_price"]
        )

    if (
        not math.isfinite(stop_execution_price)
        or stop_execution_price <= 0
        or not math.isfinite(stop_distance)
        or stop_distance <= 0
    ):
        raise ValueError("交易记录的止损方向或风险距离无效")

    estimated_stop_exit_fee = (
        stop_execution_price
        * values["quantity"]
        * exit_fee_rate
    )
    planned_risk = (
        stop_distance * values["quantity"]
        + values["entry_fee"]
        + estimated_stop_exit_fee
    )
    if not math.isfinite(planned_risk) or planned_risk <= 0:
        raise ValueError("初始风险估算无效")

    risk_multiple = values["net_pnl"] / planned_risk
    gross_return_percent = (
        values["gross_pnl"] / entry_notional * 100
    )
    net_return_percent = (
        values["net_pnl"] / entry_notional * 100
    )
    fee_drag_percent = (
        values["fees"]
        / (abs(values["gross_pnl"]) + values["fees"])
        * 100
        if values["gross_pnl"] != 0 or values["fees"] != 0
        else 0.0
    )
    exit_slippage_percent = (
        values["exit_slippage"]
        / (values["exit_reference_price"] * values["quantity"])
        * 100
    )

    derived = (
        risk_multiple,
        gross_return_percent,
        net_return_percent,
        fee_drag_percent,
        exit_slippage_percent,
    )
    if not all(math.isfinite(value) for value in derived):
        raise ValueError("交易复盘指标计算结果无效")

    if values["net_pnl"] > 0:
        outcome = "win"
    elif values["net_pnl"] < 0:
        outcome = "loss"
    else:
        outcome = "breakeven"

    notes = []
    if values["gross_pnl"] > 0 and values["net_pnl"] <= 0:
        notes.append("毛盈利被交易费用完全抵消")
    if reason.strip() == "stop_loss" and values["exit_slippage"] > 0:
        notes.append("止损成交包含不利滑点")
    if is_altcoin:
        notes.append("山寨币交易，需单独评估风险和样本表现")

    return {
        "symbol": symbol.strip().upper(),
        "side": side,
        "is_altcoin": is_altcoin,
        "exit_reason": reason.strip(),
        "outcome": outcome,
        "gross_pnl": round(values["gross_pnl"], 8),
        "fees": round(values["fees"], 8),
        "net_pnl": round(values["net_pnl"], 8),
        "planned_risk": round(planned_risk, 8),
        "r_multiple": round(risk_multiple, 6),
        "gross_return_percent": round(gross_return_percent, 6),
        "net_return_percent": round(net_return_percent, 6),
        "fee_drag_percent": round(fee_drag_percent, 6),
        "exit_slippage_percent": round(exit_slippage_percent, 6),
        "notes": notes,
        "causal_conclusion": None,
        "strategy_change_recommended": False,
    }


def review_trades(trades):
    """批量复盘交易，并按方向和山寨币标记汇总。"""
    if not isinstance(trades, list):
        raise ValueError("交易记录必须是列表")

    reviews = [review_trade(trade) for trade in trades]
    if not reviews:
        return {
            "total_trades": 0,
            "reviews": [],
            "summary": {
                "wins": 0,
                "losses": 0,
                "breakeven": 0,
                "net_pnl": 0,
                "fees": 0,
                "average_r_multiple": 0,
            },
            "by_side": {},
            "by_asset_type": {},
        }

    net_pnl = _safe_sum(
        [item["net_pnl"] for item in reviews],
        "净盈亏",
    )
    fees = _safe_sum(
        [item["fees"] for item in reviews],
        "交易费用",
    )
    average_r = _safe_sum(
        [item["r_multiple"] for item in reviews],
        "R倍数",
    ) / len(reviews)

    def summarize(items):
        if not items:
            return {
                "trades": 0,
                "wins": 0,
                "losses": 0,
                "breakeven": 0,
                "net_pnl": 0,
                "fees": 0,
                "average_r_multiple": 0,
            }
        return {
            "trades": len(items),
            "wins": sum(item["outcome"] == "win" for item in items),
            "losses": sum(item["outcome"] == "loss" for item in items),
            "breakeven": sum(
                item["outcome"] == "breakeven"
                for item in items
            ),
            "net_pnl": round(
                _safe_sum(
                    [item["net_pnl"] for item in items],
                    "分组净盈亏",
                ),
                8,
            ),
            "fees": round(
                _safe_sum(
                    [item["fees"] for item in items],
                    "分组交易费用",
                ),
                8,
            ),
            "average_r_multiple": round(
                _safe_sum(
                    [item["r_multiple"] for item in items],
                    "分组R倍数",
                ) / len(items),
                6,
            ),
        }

    return {
        "total_trades": len(reviews),
        "reviews": reviews,
        "summary": {
            "wins": sum(item["outcome"] == "win" for item in reviews),
            "losses": sum(item["outcome"] == "loss" for item in reviews),
            "breakeven": sum(
                item["outcome"] == "breakeven"
                for item in reviews
            ),
            "net_pnl": round(net_pnl, 8),
            "fees": round(fees, 8),
            "average_r_multiple": round(average_r, 6),
        },
        "by_side": {
            side: summarize([
                item for item in reviews
                if item["side"] == side
            ])
            for side in ("long", "short")
        },
        "by_asset_type": {
            "altcoin": summarize([
                item for item in reviews
                if item["is_altcoin"]
            ]),
            "non_altcoin": summarize([
                item for item in reviews
                if not item["is_altcoin"]
            ]),
        },
    }
