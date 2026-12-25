"""资金费率套利事件驱动历史回测。

输入必须区分入场时可获得的预测费率与之后实际结算的费率。
回测只在实际结算时间入账，不使用未来已结算费率生成历史信号。
该模块使用模拟交易器，不发送真实订单。
"""
import math

from backend.strategy.funding_rate_arbitrage import evaluate_funding_arbitrage
from backend.trading.funding_arbitrage_paper_trader import FundingArbitragePaperTrader
from backend.market_data.archive_activity_guard import (
    DEFAULT_ACTIVITY_LOCK_DATABASE,
    activity_lease,
)


def _valid_number(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _timestamp(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _build_funding_arbitrage_backtest_signal_from_store(
    history_store,
    *,
    symbol,
    entry_timestamp_ms,
    exit_timestamp_ms,
    next_funding_time_ms,
    funding_interval_hours,
    spot_entry_price,
    perpetual_entry_price,
    spot_exit_price,
    perpetual_exit_price,
    notional_usdt,
    basis_risk_buffer_rate,
    fee_rate,
    slippage_rate,
    funding_haircut=0.5,
    max_forecast_age_ms=30_000,
    spot_borrow_confirmation=None,
    max_borrow_confirmation_age_ms=30_000,
):
    """从持久化历史中组装单笔回测信号，按入场时点选取预测快照。

    价格由调用方提供；预测快照和实际资金费事件从历史存储读取。
    负费率方向必须提供入场时已确认的现货借币信息。
    """
    if not isinstance(symbol, str) or not symbol.strip():
        return {"status": "error", "reason": "交易对名称无效"}
    symbol = symbol.strip().upper()
    if (
        not _timestamp(entry_timestamp_ms)
        or not _timestamp(exit_timestamp_ms)
        or exit_timestamp_ms <= entry_timestamp_ms
        or not _timestamp(next_funding_time_ms)
        or next_funding_time_ms <= entry_timestamp_ms
    ):
        return {"status": "error", "reason": "回测信号时间顺序无效"}
    if not _valid_number(funding_interval_hours) or not 0 < funding_interval_hours <= 24:
        return {"status": "error", "reason": "资金费结算间隔无效"}
    if max_forecast_age_ms is not None and (
        isinstance(max_forecast_age_ms, bool)
        or not isinstance(max_forecast_age_ms, int)
        or max_forecast_age_ms <= 0
    ):
        return {"status": "error", "reason": "预测最大数据年龄无效"}
    if (
        isinstance(max_borrow_confirmation_age_ms, bool)
        or not isinstance(max_borrow_confirmation_age_ms, int)
        or max_borrow_confirmation_age_ms < 0
    ):
        return {"status": "error", "reason": "借币确认最大数据年龄无效"}
    interval_ms = int(funding_interval_hours * 3_600_000)
    if interval_ms <= 0:
        return {"status": "error", "reason": "资金费结算间隔换算无效"}

    holding_end = exit_timestamp_ms - 1
    expected_times = []
    event_time = next_funding_time_ms
    while event_time <= holding_end:
        expected_times.append(event_time)
        event_time += interval_ms
    if not expected_times:
        return {"status": "skipped", "reason": "持有期内没有资金费结算事件"}

    forecast_events = []
    for target_time in expected_times:
        forecast_snapshot = history_store.latest_forecast_as_of(
            symbol,
            target_funding_time_ms=target_time,
            as_of_timestamp_ms=entry_timestamp_ms,
            max_age_ms=max_forecast_age_ms,
        )
        if forecast_snapshot is None:
            return {
                "status": "skipped",
                "reason": f"入场时点没有可用的预测快照：缺少结算时间{target_time}对应的新鲜预测快照",
            }
        forecast_events.append({
            "funding_time_ms": target_time,
            "predicted_funding_rate": forecast_snapshot["predicted_funding_rate"],
            "forecast_timestamp_ms": forecast_snapshot["forecast_timestamp_ms"],
            "source": forecast_snapshot["source"],
        })
    forecast = forecast_events[0]

    settlements = history_store.load_settlement_events(
        symbol,
        start_time_ms=next_funding_time_ms,
        end_time_ms=holding_end,
    )
    if [event["timestamp_ms"] for event in settlements] != expected_times:
        return {
            "status": "error",
            "reason": "历史实际资金费事件缺失或与结算计划不匹配",
        }

    borrow_available = False
    borrow_rate = 0.0
    if forecast["predicted_funding_rate"] < 0:
        confirmation = spot_borrow_confirmation
        if not isinstance(confirmation, dict):
            return {
                "status": "skipped",
                "reason": "负费率方向缺少入场时的现货借币确认",
            }
        borrow_timestamp = confirmation.get("timestamp_ms")
        borrow_rate_value = confirmation.get("rate_per_hour")
        if (
            confirmation.get("symbol") != symbol
            or confirmation.get("available") is not True
            or not isinstance(confirmation.get("source"), str)
            or not confirmation["source"].strip()
            or not _timestamp(borrow_timestamp)
            or borrow_timestamp > entry_timestamp_ms
            or entry_timestamp_ms - borrow_timestamp > max_borrow_confirmation_age_ms
            or not _valid_number(borrow_rate_value)
            or borrow_rate_value < 0
        ):
            return {
                "status": "skipped",
                "reason": "现货借币确认缺失、过期或字段无效",
            }
        borrow_available = True
        borrow_rate = float(borrow_rate_value)

    actual_events = [
        {
            "timestamp_ms": event["timestamp_ms"],
            "funding_rate": event["funding_rate"],
            "mark_price": event["mark_price"],
            "spot_price": event["spot_price"],
            "spot_price_timestamp_ms": event["spot_price_timestamp_ms"],
            "spot_price_source": event["spot_price_source"],
        }
        for event in settlements
    ]
    return {
        "status": "ready",
        "signal": {
            "symbol": symbol,
            "entry_timestamp_ms": entry_timestamp_ms,
            "exit_timestamp_ms": exit_timestamp_ms,
            "forecast_timestamp_ms": forecast["forecast_timestamp_ms"],
            "forecast_source": forecast["source"],
            "spot_entry_price": spot_entry_price,
            "perpetual_entry_price": perpetual_entry_price,
            "spot_exit_price": spot_exit_price,
            "perpetual_exit_price": perpetual_exit_price,
            "predicted_funding_rate": forecast["predicted_funding_rate"],
            "predicted_funding_events": forecast_events,
            "next_funding_time_ms": next_funding_time_ms,
            "funding_interval_hours": funding_interval_hours,
            "notional_usdt": notional_usdt,
            "basis_risk_buffer_rate": basis_risk_buffer_rate,
            "funding_haircut": funding_haircut,
            "spot_borrow_available": borrow_available,
            "spot_borrow_rate_per_hour": borrow_rate,
            "actual_funding_events": actual_events,
        },
    }


def build_funding_arbitrage_backtest_signal_from_store(
    history_store,
    *,
    activity_lock_database=DEFAULT_ACTIVITY_LOCK_DATABASE,
    **kwargs,
):
    """在读取预测快照和结算历史期间登记跨进程研究租约。"""
    with activity_lease(
        activity_lock_database,
        "funding-arbitrage-backtest-signal",
    ):
        return _build_funding_arbitrage_backtest_signal_from_store(
            history_store,
            **kwargs,
        )



def run_funding_arbitrage_backtest(
    signals,
    *,
    initial_balance=200.0,
    fee_rate=0.001,
    slippage_rate=0.0005,
    max_notional_percent=0.5,
    max_leg_mismatch_percent=0.01,
):
    """按时间顺序回测预先构造的套利机会。

    每条 signal 字段：
      entry_timestamp_ms, exit_timestamp_ms, forecast_timestamp_ms,
      spot_entry_price, perpetual_entry_price, spot_exit_price,
      perpetual_exit_price, predicted_funding_rate,
      next_funding_time_ms, funding_interval_hours, notional_usdt,
      basis_risk_buffer_rate, funding_haircut,
      spot_borrow_available, spot_borrow_rate_per_hour,
      actual_funding_events=[{timestamp_ms, funding_rate, mark_price, spot_price}, ...]

    predicted_funding_rate 必须是 forecast_timestamp_ms 时可获得的预测。
    actual_funding_events 只用于之后的资金费现金流入账，不用于准入决策。
    """
    if not isinstance(signals, list):
        raise ValueError("signals必须是列表")
    if not _valid_number(initial_balance) or initial_balance <= 0:
        raise ValueError("初始资金必须为有限正数")
    if not _valid_number(fee_rate) or not 0 <= fee_rate <= 0.01:
        raise ValueError("手续费率无效")
    if not _valid_number(slippage_rate) or not 0 <= slippage_rate <= 0.02:
        raise ValueError("滑点率无效")
    if not _valid_number(max_notional_percent) or not 0 < max_notional_percent <= 0.5:
        raise ValueError("名义仓位上限无效")
    if not _valid_number(max_leg_mismatch_percent) or not 0 <= max_leg_mismatch_percent <= 0.05:
        raise ValueError("双腿偏差阈值无效")

    previous_entry = 0
    previous_exit = 0
    for index, signal in enumerate(signals):
        if not isinstance(signal, dict):
            raise ValueError(f"第{index}条回测信号格式无效")
        entry = signal.get("entry_timestamp_ms")
        exit_time = signal.get("exit_timestamp_ms")
        forecast_time = signal.get("forecast_timestamp_ms")
        if not all(_timestamp(v) for v in (entry, exit_time, forecast_time)):
            raise ValueError(f"第{index}条回测信号时间戳无效")
        if not forecast_time <= entry < exit_time:
            raise ValueError(f"第{index}条回测信号时间顺序无效")
        if entry <= previous_entry or entry < previous_exit:
            raise ValueError("回测信号必须严格按时间排序且持仓区间不得重叠")
        previous_entry, previous_exit = entry, exit_time
        predicted_rate_input = signal.get("predicted_funding_rate")
        if not _valid_number(predicted_rate_input):
            raise ValueError(f"第{index}条预测资金费率无效")
        if predicted_rate_input < 0:
            borrow_rate_input = signal.get("spot_borrow_rate_per_hour")
            if signal.get("spot_borrow_available") is not True:
                raise ValueError(f"第{index}条负费率回测未确认现货借币可用")
            if not _valid_number(borrow_rate_input) or borrow_rate_input < 0:
                raise ValueError(f"第{index}条负费率回测缺少有效借币小时利率")
        interval_hours = signal.get("funding_interval_hours")
        next_funding = signal.get("next_funding_time_ms")
        if not _valid_number(interval_hours) or not 0 < interval_hours <= 24:
            raise ValueError(f"第{index}条资金费结算间隔无效")
        if not _timestamp(next_funding) or next_funding <= entry:
            raise ValueError(f"第{index}条下一次结算时间无效")
        interval_ms = int(interval_hours * 3_600_000)
        if interval_ms <= 0:
            raise ValueError(f"第{index}条资金费结算间隔换算无效")
        expected_events = []
        event_time = next_funding
        while event_time < exit_time:
            expected_events.append(event_time)
            event_time += interval_ms
        events = signal.get("actual_funding_events", [])
        if not isinstance(events, list):
            raise ValueError(f"第{index}条实际资金费事件必须为列表")
        if len(events) != len(expected_events):
            raise ValueError(f"第{index}条实际资金费事件缺失或数量与结算计划不一致")
        last_event = entry
        for event_index, event in enumerate(events):
            if not isinstance(event, dict):
                raise ValueError(f"第{index}条实际资金费事件格式无效")
            ts = event.get("timestamp_ms")
            rate = event.get("funding_rate")
            mark = event.get("mark_price")
            if (
                not _timestamp(ts)
                or ts <= last_event
                or ts != expected_events[event_index]
            ):
                raise ValueError(f"第{index}条实际资金费事件时间缺失、错位或未按序排列")
            if not _valid_number(rate) or abs(rate) > 0.05:
                raise ValueError(f"第{index}条实际资金费率无效")
            if not _valid_number(mark) or mark <= 0:
                raise ValueError(f"第{index}条资金费结算标记价格无效")
            spot_settlement_price = event.get("spot_price")
            if not _valid_number(spot_settlement_price) or spot_settlement_price <= 0:
                raise ValueError(f"第{index}条资金费事件缺少有效现货价格")
            last_event = ts

    trader = FundingArbitragePaperTrader(
        initial_balance=float(initial_balance),
        fee_rate=float(fee_rate),
        slippage_rate=float(slippage_rate),
        max_notional_percent=float(max_notional_percent),
        max_leg_mismatch_percent=float(max_leg_mismatch_percent),
        spot_borrow_available=True,
    )
    equity_curve = [float(initial_balance)]
    equity_curve_timestamps = []
    trades = []
    skipped = []

    for index, signal in enumerate(signals):
        entry = signal["entry_timestamp_ms"]
        exit_time = signal["exit_timestamp_ms"]
        # 准入器内部会把计划平仓边界减去1毫秒，避免同一毫秒内顺序歧义。
        holding_hours = (exit_time - entry) / 3_600_000
        borrow_available = signal.get("spot_borrow_available", False)
        borrow_rate = signal.get("spot_borrow_rate_per_hour", 0.0)
        candidate = evaluate_funding_arbitrage(
            symbol=signal.get("symbol", "UNKNOWN"),
            spot_price=signal.get("spot_entry_price"),
            perpetual_mark_price=signal.get("perpetual_entry_price"),
            predicted_funding_rate=signal.get("predicted_funding_rate"),
            predicted_funding_events=signal.get("predicted_funding_events"),
            funding_interval_hours=signal.get("funding_interval_hours"),
            next_funding_time_ms=signal.get("next_funding_time_ms"),
            data_timestamp_ms=signal.get("forecast_timestamp_ms"),
            now_ms=entry,
            holding_period_hours=holding_hours,
            notional_usdt=signal.get("notional_usdt"),
            fee_rate=fee_rate,
            slippage_rate=slippage_rate,
            basis_risk_buffer_rate=signal.get("basis_risk_buffer_rate", 0.0),
            funding_haircut=signal.get("funding_haircut", 0.5),
            spot_borrow_rate_per_hour=borrow_rate,
            spot_borrow_available=borrow_available,
        )
        if candidate.get("decision") != "SIMULATED_CANDIDATE":
            skipped.append({
                "index": index,
                "symbol": signal.get("symbol"),
                "reason": candidate.get("reason", "未通过模拟准入"),
                "decision": "HOLD",
            })
            continue

        # 本笔借币费率必须写入本笔仓位，不能依赖账户级默认值。
        candidate["spot_borrow_rate_per_hour"] = borrow_rate

        opened = trader.open_position(
            candidate,
            timestamp_ms=entry,
            spot_reference_price=signal["spot_entry_price"],
            perpetual_reference_price=signal["perpetual_entry_price"],
        )
        if opened.get("status") != "opened":
            skipped.append({
                "index": index,
                "symbol": signal.get("symbol"),
                "reason": opened.get("reason", "模拟账户拒绝开仓"),
                "decision": "HOLD",
            })
            continue

        failed = None
        for event in signal.get("actual_funding_events", []):
            settled = trader.settle_funding(
                funding_rate=event["funding_rate"],
                mark_price=event["mark_price"],
                spot_price=event.get("spot_price"),
                timestamp_ms=event["timestamp_ms"],
            )
            if settled.get("status") != "settled":
                failed = settled.get("reason", "实际资金费结算失败")
                break
            position = trader.position
            spot_sign = 1 if position["spot_side"] == "long" else -1
            perpetual_sign = 1 if position["perpetual_side"] == "long" else -1
            marked_price_pnl = (
                (event["spot_price"] - position["spot_entry_price"])
                * position["spot_quantity"] * spot_sign
                + (event["mark_price"] - position["perpetual_entry_price"])
                * position["perpetual_quantity"] * perpetual_sign
            )
            marked_equity = trader.balance + marked_price_pnl
            if not math.isfinite(marked_equity):
                raise ValueError(f"第{index}笔回测结算时净值计算溢出")
            equity_curve.append(marked_equity)
            equity_curve_timestamps.append(event["timestamp_ms"])
        if failed:
            # 不伪造平仓报价；回测记录异常并停止，避免继续输出失真的绩效。
            raise ValueError(f"第{index}笔回测实际资金费入账失败：{failed}")

        closed = trader.close_position(
            timestamp_ms=exit_time,
            spot_reference_price=signal["spot_exit_price"],
            perpetual_reference_price=signal["perpetual_exit_price"],
            reason="historical_backtest_exit",
        )
        if closed.get("status") != "closed":
            raise ValueError(
                f"第{index}笔回测平仓失败：{closed.get('reason', '未知错误')}"
            )
        trades.append({
            "index": index,
            "symbol": closed["symbol"],
            "entry_timestamp_ms": entry,
            "exit_timestamp_ms": exit_time,
            "predicted_funding_rate_at_entry": signal["predicted_funding_rate"],
            "forecast_source": signal.get("forecast_source"),
            "predicted_funding_events": signal.get("predicted_funding_events"),
            "actual_funding_events": closed["funding_events"],
            "funding_income_usdt": round(closed["funding_income_usdt"], 8),
            "borrow_cost_usdt": round(
                closed["borrow_cost_usdt"] + closed["final_borrow_cost_usdt"], 8
            ),
            "gross_pnl_usdt": closed["gross_pnl_usdt"],
            "net_pnl_usdt": closed["net_pnl_usdt"],
            "final_balance": closed["final_balance"],
            "direction": closed["direction"],
        })
        equity_curve.append(trader.balance)
        equity_curve_timestamps.append(exit_time)

    peak = equity_curve[0]
    max_drawdown = 0.0
    for equity in equity_curve:
        peak = max(peak, equity)
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - equity) / peak)

    wins = sum(1 for trade in trades if trade["net_pnl_usdt"] > 0)
    total_net = trader.balance - float(initial_balance)
    return {
        "status": "success",
        "mode": "historical_paper_backtest",
        "initial_balance": round(float(initial_balance), 8),
        "final_balance": round(trader.balance, 8),
        "net_profit_usdt": round(total_net, 8),
        "return_percent": round(total_net / float(initial_balance) * 100, 8),
        "max_drawdown_percent": round(max_drawdown * 100, 8),
        "closed_trades": len(trades),
        "skipped_signals": len(skipped),
        "win_rate_percent": round(wins / len(trades) * 100, 8) if trades else 0.0,
        "trades": trades,
        "skipped": skipped,
        "equity_curve": [round(value, 8) for value in equity_curve],
        "equity_curve_timestamps_ms": equity_curve_timestamps,
        "drawdown_sampling": "initial_balance_plus_funding_settlement_marks_and_trade_exits",
        "warning": (
            "回测依赖调用方提供的历史预测快照、资金费结算时现货/永续价格和实际结算事件；"
            "预测快照必须是当时可得数据。回撤只采样资金费结算时点和交易退出点，"
            "不等于完整逐分钟/逐笔最大回撤。结果未覆盖保证金强平、订单簿冲击，"
            "借币召回及真实成交延迟，不能视为实盘收益。"
        ),
    }
