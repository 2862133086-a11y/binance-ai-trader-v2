"""资金费率套利研究服务：连接只读行情、预测输入和成本准入评估。

本服务不执行开仓；预测值与借币确认必须由独立可信来源显式提供。
"""
import math

from backend.market_data.funding_arbitrage_market_data import (
    get_funding_arbitrage_market_snapshot,
)
from backend.strategy.funding_rate_arbitrage import evaluate_funding_arbitrage


MAX_INPUT_AGE_MS = 30_000


def _hold(reason, symbol=None):
    return {
        "status": "hold",
        "decision": "HOLD",
        "strategy": "funding_rate_arbitrage",
        "symbol": symbol,
        "reason": reason,
        "mode": "research_only",
    }


def evaluate_funding_arbitrage_symbol(
    symbol,
    *,
    forecast,
    holding_period_hours,
    forecast_schedule=None,
    notional_usdt,
    fee_rate,
    slippage_rate,
    basis_risk_buffer_rate,
    funding_haircut=0.5,
    spot_borrow_confirmation=None,
    spot_borrow_rate_per_hour=None,
):
    """获取最新公开行情，并用独立预测快照进行套利初筛。

    forecast 必须包含 symbol、predicted_funding_rate、timestamp_ms、
    target_funding_time_ms、source；目标结算时间必须与交易所下一结算时间一致。
    负费率方向还必须提供借币确认对象：symbol、available=True、
    timestamp_ms、source、borrow_rate_per_hour。借币可用性与利率必须由同一
    份带时间戳的来源确认；缺失借贷利率时拒绝负费率候选。
    """
    if not isinstance(symbol, str) or not symbol.strip():
        return _hold("交易对名称无效")
    symbol = symbol.strip().upper()

    if not isinstance(forecast, dict):
        return _hold("缺少独立的下一期资金费率预测快照", symbol)
    if forecast.get("symbol") != symbol:
        return _hold("预测快照交易对与请求不匹配", symbol)
    forecast_rate = forecast.get("predicted_funding_rate")
    forecast_time = forecast.get("timestamp_ms")
    forecast_target_time = forecast.get("target_funding_time_ms")
    forecast_source = forecast.get("source")
    if (
        isinstance(forecast_rate, bool)
        or not isinstance(forecast_rate, (int, float))
        or not math.isfinite(float(forecast_rate))
    ):
        return _hold("预测资金费率无效", symbol)
    if (
        isinstance(forecast_time, bool)
        or not isinstance(forecast_time, int)
        or forecast_time <= 0
    ):
        return _hold("预测快照时间戳无效", symbol)
    if (
        isinstance(forecast_target_time, bool)
        or not isinstance(forecast_target_time, int)
        or forecast_target_time <= 0
    ):
        return _hold("预测快照缺少有效的目标结算时间", symbol)
    if not isinstance(forecast_source, str) or not forecast_source.strip():
        return _hold("预测来源必须明确记录", symbol)

    snapshot = get_funding_arbitrage_market_snapshot(symbol)
    if not isinstance(snapshot, dict) or snapshot.get("status") != "success":
        reason = snapshot.get("message", "公开市场快照不可用") if isinstance(snapshot, dict) else "公开市场快照格式无效"
        return _hold(reason, symbol)
    required_snapshot_fields = (
        "symbol", "timestamp_ms", "spot_price",
        "perpetual_mark_price", "next_funding_time_ms",
        "funding_interval_hours", "funding_interval_source",
        "observed_last_funding_rate",
    )
    if (
        snapshot.get("symbol") != symbol
        or any(field not in snapshot for field in required_snapshot_fields)
        or not isinstance(snapshot.get("funding_interval_source"), str)
        or not snapshot.get("funding_interval_source", "").strip()
    ):
        return _hold("公开市场快照字段缺失或交易对不匹配", symbol)
    now_ms = snapshot.get("timestamp_ms")
    if forecast_target_time != snapshot.get("next_funding_time_ms"):
        return _hold("预测目标结算时间与交易所下一结算时间不匹配", symbol)
    if (
        isinstance(now_ms, bool)
        or not isinstance(now_ms, int)
        or now_ms <= 0
        or forecast_time > now_ms
        or now_ms - forecast_time > MAX_INPUT_AGE_MS
    ):
        return _hold("预测快照过期或晚于市场快照", symbol)

    borrow_available = False
    confirmed_borrow_rate = 0.0
    if forecast_rate < 0:
        confirmation = spot_borrow_confirmation
        if not isinstance(confirmation, dict):
            return _hold("负资金费率方向缺少现货借币可用性确认", symbol)
        borrow_time = confirmation.get("timestamp_ms")
        confirmed_borrow_rate = confirmation.get("borrow_rate_per_hour")
        if (
            isinstance(confirmed_borrow_rate, bool)
            or not isinstance(confirmed_borrow_rate, (int, float))
            or not math.isfinite(float(confirmed_borrow_rate))
            or confirmed_borrow_rate < 0
        ):
            return _hold("现货借币小时利率缺失或无效", symbol)
        if (
            spot_borrow_rate_per_hour is not None
            and (
                isinstance(spot_borrow_rate_per_hour, bool)
                or not isinstance(spot_borrow_rate_per_hour, (int, float))
                or not math.isfinite(float(spot_borrow_rate_per_hour))
                or float(spot_borrow_rate_per_hour) != float(confirmed_borrow_rate)
            )
        ):
            return _hold("单独传入的借币利率与带来源确认不一致", symbol)
        if (
            confirmation.get("symbol") != symbol
            or confirmation.get("available") is not True
            or not isinstance(confirmation.get("source"), str)
            or not confirmation.get("source", "").strip()
            or isinstance(borrow_time, bool)
            or not isinstance(borrow_time, int)
            or borrow_time <= 0
            or borrow_time > now_ms
            or now_ms - borrow_time > MAX_INPUT_AGE_MS
        ):
            return _hold("现货借币确认缺失、过期或与交易对不匹配", symbol)
        borrow_available = True

    predicted_funding_events = None
    if forecast_schedule is not None:
        if not isinstance(forecast_schedule, list) or not forecast_schedule:
            return _hold("逐次预测计划必须是非空列表", symbol)
        predicted_funding_events = []
        for index, item in enumerate(forecast_schedule):
            if not isinstance(item, dict) or item.get("symbol") != symbol:
                return _hold(f"第{index}次预测计划交易对或格式无效", symbol)
            predicted_funding_events.append({
                "funding_time_ms": item.get("funding_time_ms"),
                "predicted_funding_rate": item.get("predicted_funding_rate"),
                "forecast_timestamp_ms": item.get("timestamp_ms"),
                "source": item.get("source"),
            })
        first = predicted_funding_events[0]
        if (
            first.get("predicted_funding_rate") != forecast_rate
            or first.get("forecast_timestamp_ms") != forecast_time
            or first.get("source") != forecast_source
        ):
            return _hold("逐次预测计划首期与主预测快照不一致", symbol)

    result = evaluate_funding_arbitrage(
        symbol=symbol,
        spot_price=snapshot["spot_price"],
        perpetual_mark_price=snapshot["perpetual_mark_price"],
        predicted_funding_rate=forecast_rate,
        predicted_funding_events=predicted_funding_events,
        funding_interval_hours=snapshot["funding_interval_hours"],
        next_funding_time_ms=snapshot["next_funding_time_ms"],
        data_timestamp_ms=forecast_time,
        now_ms=now_ms,
        holding_period_hours=holding_period_hours,
        notional_usdt=notional_usdt,
        fee_rate=fee_rate,
        slippage_rate=slippage_rate,
        basis_risk_buffer_rate=basis_risk_buffer_rate,
        funding_haircut=funding_haircut,
        spot_borrow_rate_per_hour=confirmed_borrow_rate,
        spot_borrow_available=borrow_available,
    )
    return {
        **result,
        "mode": "research_only",
        "forecast_source": forecast_source,
        "forecast_timestamp_ms": forecast_time,
        "forecast_target_funding_time_ms": forecast_target_time,
        "market_snapshot_timestamp_ms": now_ms,
        "funding_interval_source": snapshot["funding_interval_source"],
        "observed_last_funding_rate": snapshot["observed_last_funding_rate"],
        "warning": (
            result.get("warning", "")
            + " 本服务只输出研究候选，不会自动开仓；负费率方向的借币确认"
            "仍依赖外部来源的实时准确性。"
        ),
    }
