"""Chronological drift monitoring for settled funding-rate forecasts.

This is a post-settlement diagnostic only. It never changes a model or trades.
"""
import math

from backend.backtest.funding_rate_forecast_metrics import evaluate_funding_forecast_accuracy


def evaluate_funding_forecast_drift(
    forecast_snapshots, actual_settlements, *, baseline_events=20, recent_events=20,
    minimum_mae_increase=0.0001, mae_increase_ratio=1.5,
    maximum_absolute_bias_shift=0.0002, max_lead_hours=24.0,
):
    """Compare the earlier and latest unique settled-event forecast cohorts.

    For each settlement, only the latest forecast available before that
    settlement is selected. This prevents repeated snapshots for one target
    from inflating the effective event count.
    """
    if not isinstance(forecast_snapshots, list) or not isinstance(actual_settlements, list):
        return {"status": "error", "reason": "预测快照和结算数据必须是列表"}
    if (isinstance(baseline_events, bool) or not isinstance(baseline_events, int)
            or baseline_events < 5 or isinstance(recent_events, bool)
            or not isinstance(recent_events, int) or recent_events < 5):
        return {"status": "error", "reason": "基准和近期事件窗口必须至少为5个"}
    for value, name, lower, upper in (
        (minimum_mae_increase, "minimum_mae_increase", 0.0, 0.05),
        (mae_increase_ratio, "mae_increase_ratio", 1.0, 100.0),
        (maximum_absolute_bias_shift, "maximum_absolute_bias_shift", 0.0, 0.05),
        (max_lead_hours, "max_lead_hours", 0.01, 24 * 30),
    ):
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(float(value)) or not lower <= float(value) <= upper):
            return {"status": "error", "reason": f"{name}参数无效"}
    actual_by_time = {}
    expected_symbol = None
    for index, event in enumerate(actual_settlements):
        if not isinstance(event, dict):
            return {"status": "error", "reason": f"第{index}条实际结算记录格式无效"}
        timestamp = event.get("timestamp_ms")
        rate = event.get("funding_rate")
        symbol = event.get("symbol")
        if (isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp <= 0
                or timestamp in actual_by_time or isinstance(rate, bool)
                or not isinstance(rate, (int, float)) or not math.isfinite(float(rate))
                or abs(float(rate)) > 0.05):
            return {"status": "error", "reason": f"第{index}条实际结算数据无效或重复"}
        if symbol is not None:
            if not isinstance(symbol, str) or not symbol.strip():
                return {"status": "error", "reason": f"第{index}条交易对无效"}
            normalized = symbol.strip().upper()
            if expected_symbol is None:
                expected_symbol = normalized
            elif expected_symbol != normalized:
                return {"status": "error", "reason": "漂移评估不能混合多个交易对"}
        actual_by_time[timestamp] = float(rate)
    latest_by_target = {}
    seen = set()
    for index, forecast in enumerate(forecast_snapshots):
        if not isinstance(forecast, dict):
            return {"status": "error", "reason": f"第{index}条预测快照格式无效"}
        target = forecast.get("target_funding_time_ms")
        created = forecast.get("forecast_timestamp_ms")
        predicted = forecast.get("predicted_funding_rate")
        source = forecast.get("source")
        symbol = forecast.get("symbol")
        if (isinstance(target, bool) or not isinstance(target, int) or target <= 0
                or isinstance(created, bool) or not isinstance(created, int)
                or created <= 0 or created >= target or isinstance(predicted, bool)
                or not isinstance(predicted, (int, float))
                or not math.isfinite(float(predicted)) or abs(float(predicted)) > 0.05
                or not isinstance(source, str) or not source.strip()):
            return {"status": "error", "reason": f"第{index}条预测快照字段无效"}
        if symbol is not None:
            if not isinstance(symbol, str) or not symbol.strip():
                return {"status": "error", "reason": f"第{index}条交易对无效"}
            normalized = symbol.strip().upper()
            if expected_symbol is None:
                expected_symbol = normalized
            elif expected_symbol != normalized:
                return {"status": "error", "reason": "漂移评估不能混合多个交易对"}
        identity = (target, created, source.strip())
        if identity in seen:
            return {"status": "error", "reason": "预测快照存在重复记录"}
        seen.add(identity)
        if target not in actual_by_time:
            continue
        lead_hours = (target - created) / 3_600_000
        if lead_hours > max_lead_hours:
            continue
        current = latest_by_target.get(target)
        if current is None or created > current["forecast_timestamp_ms"]:
            latest_by_target[target] = {
                "symbol": normalized if symbol is not None else expected_symbol or "UNKNOWN",
                "target_funding_time_ms": target,
                "forecast_timestamp_ms": created,
                "predicted_funding_rate": float(predicted),
                "source": source.strip(),
            }
    ordered_targets = sorted(latest_by_target)
    required = baseline_events + recent_events
    if len(ordered_targets) < required:
        return {
            "status": "insufficient_data", "matched_unique_events": len(ordered_targets),
            "required_unique_events": required, "drift_detected": False,
            "warning": "结算事件样本不足，不据此调整模型或交易行为。",
        }
    selected = [latest_by_target[target] for target in ordered_targets[-required:]]
    actual_rows = [{"timestamp_ms": target, "funding_rate": actual_by_time[target],
                    **({"symbol": expected_symbol} if expected_symbol else {})}
                   for target in ordered_targets[-required:]]
    scores = evaluate_funding_forecast_accuracy(selected, actual_rows)
    if scores.get("status") != "success":
        return {"status": "error", "reason": "预测准确率评估失败", "details": scores}
    baseline_rows = selected[:baseline_events]
    recent_rows = selected[baseline_events:]
    baseline_actuals = actual_rows[:baseline_events]
    recent_actuals = actual_rows[baseline_events:]
    baseline = evaluate_funding_forecast_accuracy(baseline_rows, baseline_actuals)
    recent = evaluate_funding_forecast_accuracy(recent_rows, recent_actuals)
    baseline_metrics = baseline["metrics"]
    recent_metrics = recent["metrics"]
    mae_increase = recent_metrics["mae"] - baseline_metrics["mae"]
    ratio = (recent_metrics["mae"] / baseline_metrics["mae"]
             if baseline_metrics["mae"] > 0 else None)
    bias_shift = abs(recent_metrics["mean_error"] - baseline_metrics["mean_error"])
    mae_drift = (mae_increase >= minimum_mae_increase and
                 (ratio is None or ratio >= mae_increase_ratio))
    detected = mae_drift or bias_shift >= maximum_absolute_bias_shift
    return {
        "status": "success", "method": "latest_forecast_per_settlement_chronological_drift",
        "matched_unique_events": len(ordered_targets),
        "baseline": baseline_metrics, "recent": recent_metrics,
        "mae_increase": mae_increase, "mae_increase_ratio": ratio,
        "absolute_bias_shift": bias_shift, "drift_detected": detected,
        "automatic_model_update": False, "automatic_strategy_selection": False,
        "trading_authorized": False,
        "warning": ("仅对已发生结算的历史预测做时间顺序漂移筛查；每个目标结算只选用当时可获得的最新预测。"
            "事件数量较少、市场制度变化、预测提前量差异和数据源变化都可能影响结果。"
            "漂移告警不自动重训模型、不改变风险参数，也不授权交易。"),
    }
