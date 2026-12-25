"""资金费率套利确定性压力回测。

场景覆盖基差突变、滑点扩大、可执行名义金额下降和单腿失败。
单腿失败使用显式的未对冲价格冲击假设，不伪装成真实盘口/队列撮合。
"""
import math

from backend.backtest.funding_arbitrage_backtest import (
    run_funding_arbitrage_backtest,
)


def _valid_number(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _validate_scenarios(signals, scenarios):
    if not isinstance(signals, list):
        raise ValueError("signals必须是列表")
    for signal_index, signal in enumerate(signals):
        if not isinstance(signal, dict):
            raise ValueError(f"第{signal_index}条回测信号格式无效")
        if not _valid_number(signal.get("notional_usdt")) or signal["notional_usdt"] <= 0:
            raise ValueError(f"第{signal_index}条回测信号名义金额无效")
        if not _valid_number(signal.get("predicted_funding_rate")):
            raise ValueError(f"第{signal_index}条预测资金费率无效")
    if not isinstance(scenarios, list) or not scenarios:
        raise ValueError("scenarios必须是非空列表")
    if len(scenarios) > 20:
        raise ValueError("压力场景不能超过20个")
    names = set()
    normalized = []
    allowed = {
        "name",
        "basis_shock_bps",
        "slippage_multiplier",
        "max_executable_notional_usdt",
        "minimum_fill_notional_usdt",
        "leg_failure_cases",
    }
    for scenario_index, scenario in enumerate(scenarios):
        if not isinstance(scenario, dict) or set(scenario) - allowed:
            raise ValueError(f"第{scenario_index + 1}个压力场景格式或字段无效")
        name = scenario.get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > 80:
            raise ValueError(f"第{scenario_index + 1}个压力场景名称无效")
        name = name.strip()
        if name in names:
            raise ValueError("压力场景名称不能重复")
        names.add(name)

        basis_shock = scenario.get("basis_shock_bps", 0.0)
        if not _valid_number(basis_shock) or not 0 <= basis_shock <= 5_000:
            raise ValueError(f"场景{name}的basis_shock_bps无效")
        slippage_multiplier = scenario.get("slippage_multiplier", 1.0)
        if (
            not _valid_number(slippage_multiplier)
            or not 1 <= slippage_multiplier <= 20
        ):
            raise ValueError(f"场景{name}的slippage_multiplier无效")
        capacity = scenario.get("max_executable_notional_usdt")
        if capacity is not None and (
            not _valid_number(capacity) or capacity <= 0
        ):
            raise ValueError(f"场景{name}的可执行名义金额上限无效")
        minimum_fill = scenario.get("minimum_fill_notional_usdt", 5.0)
        if not _valid_number(minimum_fill) or not 0 < minimum_fill <= 100_000:
            raise ValueError(f"场景{name}的最小成交名义金额无效")

        failure_cases = scenario.get("leg_failure_cases", [])
        if not isinstance(failure_cases, list):
            raise ValueError(f"场景{name}的leg_failure_cases必须是列表")
        seen_indices = set()
        normalized_failures = []
        for case_index, case in enumerate(failure_cases):
            if not isinstance(case, dict) or set(case) - {
                "signal_index",
                "failed_leg",
                "adverse_move_bps",
                "unhedged_notional_usdt",
                "timestamp_ms",
            }:
                raise ValueError(f"场景{name}第{case_index + 1}个单腿失败案例格式无效")
            signal_index = case.get("signal_index")
            if (
                isinstance(signal_index, bool)
                or not isinstance(signal_index, int)
                or not 0 <= signal_index < len(signals)
                or signal_index in seen_indices
            ):
                raise ValueError(f"场景{name}的单腿失败signal_index无效或重复")
            seen_indices.add(signal_index)
            failed_leg = case.get("failed_leg")
            if not isinstance(failed_leg, str) or failed_leg not in {"spot", "perpetual"}:
                raise ValueError(f"场景{name}的failed_leg必须是spot或perpetual")
            adverse_move = case.get("adverse_move_bps")
            if not _valid_number(adverse_move) or not 0 < adverse_move <= 5_000:
                raise ValueError(f"场景{name}的单腿不利价格冲击无效")
            unhedged_notional = case.get(
                "unhedged_notional_usdt", signals[signal_index].get("notional_usdt")
            )
            if (
                not _valid_number(unhedged_notional)
                or unhedged_notional <= 0
                or unhedged_notional > signals[signal_index].get("notional_usdt", 0)
            ):
                raise ValueError(f"场景{name}的未对冲名义金额无效")
            timestamp_ms = case.get(
                "timestamp_ms", signals[signal_index].get("entry_timestamp_ms")
            )
            if (
                isinstance(timestamp_ms, bool)
                or not isinstance(timestamp_ms, int)
                or not signals[signal_index].get("entry_timestamp_ms", 0)
                <= timestamp_ms
                < signals[signal_index].get("exit_timestamp_ms", 0)
            ):
                raise ValueError(f"场景{name}的单腿失败时间戳无效")
            normalized_failures.append({
                "signal_index": signal_index,
                "failed_leg": failed_leg,
                "adverse_move_bps": float(adverse_move),
                "unhedged_notional_usdt": float(unhedged_notional),
                "timestamp_ms": timestamp_ms,
            })
        normalized.append({
            "name": name,
            "basis_shock_bps": float(basis_shock),
            "slippage_multiplier": float(slippage_multiplier),
            "max_executable_notional_usdt": (
                None if capacity is None else float(capacity)
            ),
            "minimum_fill_notional_usdt": float(minimum_fill),
            "leg_failure_cases": normalized_failures,
        })
    return normalized


def _scenario_result(
    signals,
    scenario,
    *,
    initial_balance,
    fee_rate,
    slippage_rate,
    max_notional_percent,
    max_leg_mismatch_percent,
):
    scenario_slippage = float(slippage_rate) * scenario["slippage_multiplier"]
    if scenario_slippage > 0.02:
        raise ValueError(
            f"场景{scenario['name']}的放大滑点超过回测支持上限2%"
        )

    failure_by_index = {
        case["signal_index"]: case
        for case in scenario["leg_failure_cases"]
    }
    balance = float(initial_balance)
    equity_curve = [balance]
    equity_timestamps = []
    trades = []
    skipped = []
    liquidity_scaled = []
    liquidity_rejected = []
    leg_failure_events = []

    for signal_index, original in enumerate(signals):
        if balance <= 0:
            skipped.append({
                "index": signal_index,
                "symbol": original.get("symbol"),
                "reason": "此前压力损失已耗尽模拟账户余额",
                "decision": "HOLD",
            })
            continue

        capacity = scenario["max_executable_notional_usdt"]
        requested_notional = original.get("notional_usdt")
        executable_notional = requested_notional
        if capacity is not None:
            executable_notional = min(requested_notional, capacity)
            if executable_notional < scenario["minimum_fill_notional_usdt"]:
                liquidity_rejected.append({
                    "signal_index": signal_index,
                    "requested_notional_usdt": requested_notional,
                    "available_notional_usdt": capacity,
                    "reason": "可执行流动性低于最小成交金额",
                })
                skipped.append({
                    "index": signal_index,
                    "symbol": original.get("symbol"),
                    "reason": "压力场景下流动性不足",
                    "decision": "HOLD",
                })
                continue
            if executable_notional < requested_notional:
                liquidity_scaled.append({
                    "signal_index": signal_index,
                    "requested_notional_usdt": requested_notional,
                    "executed_notional_usdt": executable_notional,
                })

        failure = failure_by_index.get(signal_index)
        if failure is not None:
            filled_notional = min(
                failure["unhedged_notional_usdt"],
                executable_notional,
                balance * max_notional_percent,
            )
            if filled_notional < scenario["minimum_fill_notional_usdt"]:
                skipped.append({
                    "index": signal_index,
                    "symbol": original.get("symbol"),
                    "reason": "单腿失败前可执行金额低于最小成交金额",
                    "decision": "HOLD",
                })
                continue
            price_loss = filled_notional * failure["adverse_move_bps"] / 10_000
            one_leg_execution_cost = 2 * filled_notional * (
                float(fee_rate) + scenario_slippage
            )
            loss = price_loss + one_leg_execution_cost
            balance -= loss
            filled_leg = "perpetual" if failure["failed_leg"] == "spot" else "spot"
            leg_failure_events.append({
                "signal_index": signal_index,
                "symbol": original.get("symbol"),
                "failed_leg": failure["failed_leg"],
                "filled_unhedged_leg": filled_leg,
                "unhedged_notional_usdt": round(filled_notional, 8),
                "adverse_move_bps": failure["adverse_move_bps"],
                "price_loss_usdt": round(price_loss, 8),
                "entry_and_emergency_exit_cost_usdt": round(
                    one_leg_execution_cost, 8
                ),
                "emergency_unwind_loss_usdt": round(loss, 8),
                "timestamp_ms": failure["timestamp_ms"],
                "balance_after": round(balance, 8),
                "recovery_simulated": False,
            })
            equity_curve.append(balance)
            equity_timestamps.append(failure["timestamp_ms"])
            continue

        signal = dict(original)
        signal["notional_usdt"] = executable_notional
        if scenario["basis_shock_bps"] > 0:
            shock = scenario["basis_shock_bps"] / 10_000
            if signal["predicted_funding_rate"] >= 0:
                # 正费率：现货多、永续空；永续相对现货上行会扩大不利基差。
                signal["perpetual_exit_price"] *= 1 + shock
            else:
                # 负费率：现货空、永续多；永续相对现货下行会扩大不利基差。
                signal["perpetual_exit_price"] *= 1 - shock
            if signal["perpetual_exit_price"] <= 0:
                raise ValueError("基差压力导致永续退出价格非正")
        result = run_funding_arbitrage_backtest(
            [signal],
            initial_balance=balance,
            fee_rate=fee_rate,
            slippage_rate=scenario_slippage,
            max_notional_percent=max_notional_percent,
            max_leg_mismatch_percent=max_leg_mismatch_percent,
        )
        for trade in result["trades"]:
            normalized_trade = dict(trade)
            normalized_trade["index"] = signal_index
            trades.append(normalized_trade)
        for item in result["skipped"]:
            normalized_skip = dict(item)
            normalized_skip["index"] = signal_index
            skipped.append(normalized_skip)
        for point, timestamp in zip(
            result["equity_curve"][1:],
            result["equity_curve_timestamps_ms"],
        ):
            equity_curve.append(point)
            equity_timestamps.append(timestamp)
        balance = result["final_balance"]

    peak = equity_curve[0]
    max_drawdown = 0.0
    for equity in equity_curve:
        peak = max(peak, equity)
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - equity) / peak)
    wins = sum(1 for trade in trades if trade["net_pnl_usdt"] > 0)
    failure_loss = sum(
        item["emergency_unwind_loss_usdt"] for item in leg_failure_events
    )
    return {
        "status": "success",
        "mode": "historical_paper_stress_backtest",
        "scenario": scenario["name"],
        "parameters": {
            "basis_shock_bps": scenario["basis_shock_bps"],
            "slippage_multiplier": scenario["slippage_multiplier"],
            "max_executable_notional_usdt": scenario[
                "max_executable_notional_usdt"
            ],
            "minimum_fill_notional_usdt": scenario[
                "minimum_fill_notional_usdt"
            ],
            "leg_failure_cases": scenario["leg_failure_cases"],
            "effective_slippage_rate": scenario_slippage,
        },
        "initial_balance": round(float(initial_balance), 8),
        "final_balance": round(balance, 8),
        "net_profit_usdt": round(balance - float(initial_balance), 8),
        "return_percent": round(
            (balance - float(initial_balance)) / float(initial_balance) * 100,
            8,
        ),
        "max_drawdown_percent": round(max_drawdown * 100, 8),
        "closed_trades": len(trades),
        "skipped_signals": len(skipped),
        "win_rate_percent": round(
            wins / len(trades) * 100, 8
        ) if trades else 0.0,
        "trades": trades,
        "skipped": skipped,
        "liquidity_scaled_signals": liquidity_scaled,
        "liquidity_rejected_signals": liquidity_rejected,
        "leg_failure_events": leg_failure_events,
        "total_leg_failure_loss_usdt": round(failure_loss, 8),
        "equity_curve": [round(value, 8) for value in equity_curve],
        "equity_curve_timestamps_ms": equity_timestamps,
        "warning": (
            "这是确定性压力假设，不是逐档订单簿/队列仿真。基差冲击施加于退出永续标记价；"
            "流动性通过可执行名义金额上限缩放或拒绝；单腿失败按指定未对冲价格冲击、"
            "单腿往返手续费和滑点估算紧急退出损失，未模拟真实修复重试和交易所回报延迟。"
        ),
    }


def run_funding_arbitrage_stress_backtest(
    signals,
    scenarios,
    *,
    initial_balance=200.0,
    fee_rate=0.001,
    slippage_rate=0.0005,
    max_notional_percent=0.5,
    max_leg_mismatch_percent=0.01,
):
    """运行基准回测和多个确定性压力场景，不会改变实盘或纸面运行参数。"""
    baseline = run_funding_arbitrage_backtest(
        signals,
        initial_balance=initial_balance,
        fee_rate=fee_rate,
        slippage_rate=slippage_rate,
        max_notional_percent=max_notional_percent,
        max_leg_mismatch_percent=max_leg_mismatch_percent,
    )
    normalized_scenarios = _validate_scenarios(signals, scenarios)
    results = [
        _scenario_result(
            signals,
            scenario,
            initial_balance=initial_balance,
            fee_rate=fee_rate,
            slippage_rate=slippage_rate,
            max_notional_percent=max_notional_percent,
            max_leg_mismatch_percent=max_leg_mismatch_percent,
        )
        for scenario in normalized_scenarios
    ]
    return {
        "status": "success",
        "mode": "funding_arbitrage_stress_suite",
        "baseline": baseline,
        "scenarios": results,
        "automatic_strategy_selection": False,
        "deployment_authorized": False,
    }
