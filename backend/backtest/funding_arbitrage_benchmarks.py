"""资金费率套利与同区间基准策略成本后比较。

基准仅用于研究：现金、现货方向性做多，以及扣除资金费收入后的
同一套利交易价格/成本结果。不会执行交易或自动选择策略。
"""

import math

from backend.backtest.funding_arbitrage_backtest import (
    run_funding_arbitrage_backtest,
)


def _valid_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _curve_metrics(initial_balance, balances):
    peak = float(initial_balance)
    max_drawdown = 0.0
    for balance in balances:
        peak = max(peak, balance)
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - balance) / peak)
    final_balance = balances[-1] if balances else float(initial_balance)
    net_profit = final_balance - float(initial_balance)
    return {
        "initial_balance": round(float(initial_balance), 8),
        "final_balance": round(final_balance, 8),
        "net_profit_usdt": round(net_profit, 8),
        "return_percent": round(net_profit / float(initial_balance) * 100, 8),
        "max_drawdown_percent": round(max_drawdown * 100, 8),
    }


def _spot_long_benchmark(
    signals,
    *,
    initial_balance,
    fee_rate,
    slippage_rate,
    max_notional_percent,
):
    balance = float(initial_balance)
    balances = [balance]
    trades = []
    skipped = []
    for index, signal in enumerate(signals):
        if balance <= 0:
            skipped.append({
                "signal_index": index,
                "symbol": signal.get("symbol"),
                "reason": "此前现货基准损失已耗尽模拟余额",
            })
            continue
        requested = float(signal["notional_usdt"])
        notional = min(requested, balance * float(max_notional_percent))
        if notional <= 0:
            skipped.append({
                "signal_index": index,
                "symbol": signal.get("symbol"),
                "reason": "可用现货基准名义金额不足",
            })
            continue
        entry_price = float(signal["spot_entry_price"]) * (1 + slippage_rate)
        exit_price = float(signal["spot_exit_price"]) * (1 - slippage_rate)
        if entry_price <= 0 or exit_price <= 0:
            raise ValueError("现货方向性基准的滑点成交价格无效")
        quantity = notional / entry_price
        entry_fee = notional * fee_rate
        exit_notional = quantity * exit_price
        exit_fee = exit_notional * fee_rate
        gross_pnl = exit_notional - notional
        fees = entry_fee + exit_fee
        net_pnl = gross_pnl - fees
        if not all(math.isfinite(value) for value in (
            quantity, entry_fee, exit_notional, exit_fee, gross_pnl, fees, net_pnl,
        )):
            raise ValueError("现货方向性基准计算溢出")
        balance += net_pnl
        if not math.isfinite(balance):
            raise ValueError("现货方向性基准账户余额无效")
        balances.append(balance)
        trades.append({
            "signal_index": index,
            "symbol": signal.get("symbol"),
            "notional_usdt": round(notional, 8),
            "quantity": round(quantity, 12),
            "entry_execution_price": round(entry_price, 8),
            "exit_execution_price": round(exit_price, 8),
            "gross_pnl_usdt": round(gross_pnl, 8),
            "fees_usdt": round(fees, 8),
            "net_pnl_usdt": round(net_pnl, 8),
            "balance_after": round(balance, 8),
        })
    result = _curve_metrics(initial_balance, balances)
    result.update({
        "benchmark": "spot_long",
        "closed_trades": len(trades),
        "skipped_signals": len(skipped),
        "trades": trades,
        "skipped": skipped,
        "drawdown_sampling": "initial_balance_plus_signal_exit_points",
    })
    return result


def compare_funding_arbitrage_to_benchmarks(
    signals,
    *,
    initial_balance=200.0,
    fee_rate=0.001,
    slippage_rate=0.0005,
    max_notional_percent=0.5,
    max_leg_mismatch_percent=0.01,
):
    """在相同信号区间比较资金费套利、现金和现货方向性做多。"""
    if not isinstance(signals, list) or not signals:
        raise ValueError("signals必须是非空列表")
    if len(signals) > 20_000:
        raise ValueError("signals超过基准比较上限")
    arbitrage = run_funding_arbitrage_backtest(
        signals,
        initial_balance=initial_balance,
        fee_rate=fee_rate,
        slippage_rate=slippage_rate,
        max_notional_percent=max_notional_percent,
        max_leg_mismatch_percent=max_leg_mismatch_percent,
    )

    spot_long = _spot_long_benchmark(
        signals,
        initial_balance=initial_balance,
        fee_rate=fee_rate,
        slippage_rate=slippage_rate,
        max_notional_percent=max_notional_percent,
    )

    funding_income = math.fsum(
        float(trade["funding_income_usdt"]) for trade in arbitrage["trades"]
    )
    borrow_cost = math.fsum(
        float(trade["borrow_cost_usdt"]) for trade in arbitrage["trades"]
    )
    price_only_trade_pnls = [
        float(trade["net_pnl_usdt"]) - float(trade["funding_income_usdt"])
        for trade in arbitrage["trades"]
    ]
    price_only_net = math.fsum(price_only_trade_pnls)
    if not all(math.isfinite(value) for value in (
        funding_income, borrow_cost, price_only_net,
    )):
        raise ValueError("套利基准归因汇总溢出")
    price_only_balances = [float(initial_balance)]
    for pnl in price_only_trade_pnls:
        next_balance = price_only_balances[-1] + pnl
        if not math.isfinite(next_balance):
            raise ValueError("套利价格成本基准余额无效")
        price_only_balances.append(next_balance)
    price_only_metrics = _curve_metrics(initial_balance, price_only_balances)

    cash = {
        "benchmark": "cash",
        "initial_balance": round(float(initial_balance), 8),
        "final_balance": round(float(initial_balance), 8),
        "net_profit_usdt": 0.0,
        "return_percent": 0.0,
        "max_drawdown_percent": 0.0,
        "closed_trades": 0,
        "skipped_signals": len(signals),
    }
    price_only = {
        "benchmark": "delta_neutral_price_and_cost_without_funding",
        "initial_balance": round(float(initial_balance), 8),
        "final_balance": price_only_metrics["final_balance"],
        "net_profit_usdt": price_only_metrics["net_profit_usdt"],
        "return_percent": price_only_metrics["return_percent"],
        "max_drawdown_percent": price_only_metrics["max_drawdown_percent"],
        "closed_trades": arbitrage["closed_trades"],
        "skipped_signals": arbitrage["skipped_signals"],
        "funding_income_removed_usdt": round(funding_income, 8),
        "borrow_cost_retained_usdt": round(borrow_cost, 8),
        "drawdown_sampling": "initial_balance_plus_arbitrage_trade_exit_points",
    }
    funding_strategy = {
        "benchmark": "funding_arbitrage",
        "initial_balance": arbitrage["initial_balance"],
        "final_balance": arbitrage["final_balance"],
        "net_profit_usdt": arbitrage["net_profit_usdt"],
        "return_percent": arbitrage["return_percent"],
        "max_drawdown_percent": arbitrage["max_drawdown_percent"],
        "closed_trades": arbitrage["closed_trades"],
        "skipped_signals": arbitrage["skipped_signals"],
        "win_rate_percent": arbitrage["win_rate_percent"],
        "funding_income_usdt": round(funding_income, 8),
        "borrow_cost_usdt": round(borrow_cost, 8),
        "drawdown_sampling": arbitrage["drawdown_sampling"],
    }
    benchmarks = [funding_strategy, cash, spot_long, price_only]
    return {
        "status": "success",
        "mode": "same_period_cost_adjusted_benchmark_comparison",
        "initial_balance": round(float(initial_balance), 8),
        "signal_count": len(signals),
        "execution_costs": {
            "fee_rate_per_leg": float(fee_rate),
            "slippage_rate_per_leg": float(slippage_rate),
            "max_notional_percent": float(max_notional_percent),
            "max_leg_mismatch_percent": float(max_leg_mismatch_percent),
        },
        "benchmarks": benchmarks,
        "funding_arbitrage_details": arbitrage,
        "comparison_scope": "same_non_overlapping_signal_intervals",
        "automatic_strategy_selection": False,
        "deployment_authorized": False,
        "warning": (
            "现货方向性基准仅模拟现货做多，不代表完整多空方向策略；"
            "价格/成本基准从已成交套利交易中移除资金费收入，但保留借币成本和费用，"
            "未独立重算基差风险准备金。各基准均使用相同初始余额和信号时间区间，"
            "现货基准按每条信号名义金额并受余额仓位上限约束。"
            "套利回撤只采样资金费结算和退出时点；现货基准只采样退出点，"
            "因此回撤口径并非完全等价。该比较不是投资建议或实盘收益证明。"
        ),
    }
