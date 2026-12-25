"""逐笔聚合成交驱动的限价队列敏感性研究（仅研究/模拟，不接入交易执行）。"""

from collections import defaultdict
from decimal import Decimal, InvalidOperation

from backend.trading.agg_trade_queue_replay import replay_limit_queue_from_agg_trades

MAX_SAMPLES = 1000
MAX_EVENTS_PER_SAMPLE = 10000
MAX_TOTAL_EVENTS = 200000
DEFAULT_QUEUE_AHEAD_MULTIPLIERS = (0.0, 0.5, 1.0, 2.0)


def _finite_nonnegative(value, name):
    if isinstance(value, bool):
        raise ValueError(f"{name}无效")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{name}无效") from None
    if not number.is_finite() or number < 0:
        raise ValueError(f"{name}必须是有限非负数")
    return number


def build_agg_trade_execution_research_report(
    samples, *, queue_ahead_multipliers=DEFAULT_QUEUE_AHEAD_MULTIPLIERS
):
    """按市场环境比较不同前置队列假设下的历史成交回放结果。

    每个样本必须显式提供已知的历史 aggTrade 事件、订单参数、基准前置队列数量
    和市场环境标签。环境标签应来自下单决策时已知的信息，不得使用未来数据。
    本报告只做队列假设敏感性分析，不将公开 aggTrade 误认为完整盘口或自身订单回报。
    """
    if not isinstance(samples, list) or not samples:
        raise ValueError("研究样本必须是非空列表")
    if len(samples) > MAX_SAMPLES:
        raise ValueError("研究样本数量超过上限")
    if not isinstance(queue_ahead_multipliers, (list, tuple)) or not queue_ahead_multipliers:
        raise ValueError("前置队列倍率必须是非空列表")
    if len(queue_ahead_multipliers) > 10:
        raise ValueError("前置队列倍率数量超过上限")

    multipliers = []
    seen_multipliers = set()
    for value in queue_ahead_multipliers:
        multiplier = _finite_nonnegative(value, "前置队列倍率")
        if multiplier > Decimal("1000"):
            raise ValueError("前置队列倍率不能超过1000")
        if multiplier in seen_multipliers:
            raise ValueError("前置队列倍率不能重复")
        seen_multipliers.add(multiplier)
        multipliers.append(multiplier)

    total_events = 0
    rows = []
    grouped = defaultdict(list)
    for index, sample in enumerate(samples):
        if not isinstance(sample, dict):
            raise ValueError(f"第{index + 1}个研究样本格式无效")
        regime = sample.get("regime")
        if not isinstance(regime, str) or not regime.strip() or len(regime) > 80:
            raise ValueError(f"第{index + 1}个样本缺少有效市场环境标签")
        events = sample.get("events")
        if not isinstance(events, list) or not events:
            raise ValueError(f"第{index + 1}个样本缺少历史成交事件")
        if len(events) > MAX_EVENTS_PER_SAMPLE:
            raise ValueError(f"第{index + 1}个样本成交事件超过上限")
        total_events += len(events)
        if total_events > MAX_TOTAL_EVENTS:
            raise ValueError("研究批次总成交事件数量超过上限")

        base_queue = _finite_nonnegative(
            sample.get("queue_ahead_quantity"), "基准前置队列数量"
        )
        replay_args = {
            "events": events,
            "symbol": sample.get("symbol"),
            "side": sample.get("side"),
            "limit_price": sample.get("limit_price"),
            "order_quantity": sample.get("order_quantity"),
        }
        scenario_results = []
        for multiplier in multipliers:
            assumed_queue = base_queue * multiplier
            if not assumed_queue.is_finite():
                raise ValueError("前置队列倍率计算溢出")
            replay = replay_limit_queue_from_agg_trades(
                **replay_args,
                queue_ahead_quantity=str(assumed_queue),
            )
            scenario = {
                "queue_ahead_multiplier": float(multiplier),
                "assumed_queue_ahead_quantity": str(assumed_queue),
                "status": replay["status"],
                "filled_quantity": replay["filled_quantity"],
                "remaining_quantity": replay["remaining_quantity"],
                "fill_ratio": replay["fill_ratio"],
                "matched_trade_events": replay["matched_trade_events"],
                "id_gap_count": replay["id_gap_count"],
                "id_sequence_contiguous": replay["id_sequence_contiguous"],
            }
            scenario_results.append(scenario)
            grouped[regime].append(scenario)

        rows.append({
            "sample_id": str(sample.get("sample_id", index + 1)),
            "regime": regime.strip(),
            "symbol": replay_args["symbol"].upper()
            if isinstance(replay_args["symbol"], str) else replay_args["symbol"],
            "side": replay_args["side"],
            "first_trade_id": replay["first_trade_id"],
            "last_trade_id": replay["last_trade_id"],
            "scenarios": scenario_results,
        })

    summaries = []
    for regime, scenarios in sorted(grouped.items()):
        ratios = [item["fill_ratio"] for item in scenarios]
        summaries.append({
            "regime": regime,
            "scenario_count": len(scenarios),
            "mean_estimated_fill_ratio": round(sum(ratios) / len(ratios), 8),
            "full_fill_count": sum(item["status"] == "filled" for item in scenarios),
            "partial_fill_count": sum(item["status"] == "partial" for item in scenarios),
            "no_fill_count": sum(item["status"] == "no_fill" for item in scenarios),
            "scenarios_with_id_gaps": sum(item["id_gap_count"] > 0 for item in scenarios),
        })

    return {
        "status": "success",
        "mode": "research_only_agg_trade_queue_sensitivity",
        "sample_count": len(rows),
        "event_count": total_events,
        "queue_ahead_multipliers": [float(item) for item in multipliers],
        "samples": rows,
        "regime_summaries": summaries,
        "lookahead_safe": "caller_must_supply_regime_known_at_decision_time",
        "execution_enabled": False,
        "automatic_strategy_selection": False,
        "warning": (
            "结果仅比较不同前置队列假设下的历史公开aggTrade成交量回放；"
            "aggTrade不包含完整订单簿增量、撤单历史、隐藏流动性或本策略自身订单回报，且聚合成交数量可能包含RPI订单。"
            "估算成交率不是实测成交率，不得据此宣称模型已校准或保证可成交。"
        ),
    }
