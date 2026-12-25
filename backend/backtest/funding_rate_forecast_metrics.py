"""资金费率预测误差评估。

只比较预测时间早于目标结算时间的预测快照与真实结算值。
同一结算事件选取入场/结算前最新的预测快照，避免重复快照重复计权。
"""
import math
import sqlite3

from backend.market_data.archive_activity_guard import (
    DEFAULT_ACTIVITY_LOCK_DATABASE,
    activity_lease,
)
from collections import defaultdict


def _finite(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _sign(value):
    return 1 if value > 0 else -1 if value < 0 else 0


def _metrics(rows):
    if not rows:
        return {
            "sample_count": 0,
            "mae": None,
            "rmse": None,
            "mean_error": None,
            "direction_accuracy_percent": None,
            "mean_lead_time_hours": None,
        }
    errors = [row["predicted"] - row["actual"] for row in rows]
    absolute = [abs(error) for error in errors]
    squared = [error * error for error in errors]
    direction_hits = sum(
        1 for row in rows if _sign(row["predicted"]) == _sign(row["actual"])
    )
    lead_hours = [
        row["target_time"] - row["forecast_time"] for row in rows
    ]
    return {
        "sample_count": len(rows),
        "mae": math.fsum(absolute) / len(rows),
        "rmse": math.sqrt(math.fsum(squared) / len(rows)),
        "mean_error": math.fsum(errors) / len(rows),
        "direction_accuracy_percent": direction_hits / len(rows) * 100,
        "mean_lead_time_hours": (
            math.fsum(lead_hours) / len(lead_hours) / 3_600_000
        ),
    }


def evaluate_funding_forecast_accuracy(forecast_snapshots, actual_settlements):
    """按目标结算时间对齐每个预测快照与实际费率。

    每个预测快照单独计为一个样本；同一结算事件的多次预测会分别计入，
    因此应同时查看 unique_target_count 和平均预测提前量。
    """
    if not isinstance(forecast_snapshots, list) or not isinstance(actual_settlements, list):
        return {"status": "error", "reason": "预测快照和实际结算数据必须为列表"}

    all_records = [*actual_settlements, *forecast_snapshots]
    symbol_required = any(
        isinstance(record, dict) and "symbol" in record
        for record in all_records
    )
    if symbol_required and any(
        not isinstance(record, dict) or "symbol" not in record
        for record in all_records
    ):
        return {"status": "error", "reason": "混合交易对评估时每条记录都必须提供symbol"}

    actual_by_time = {}
    expected_symbol = None
    for index, event in enumerate(actual_settlements):
        if not isinstance(event, dict):
            return {"status": "error", "reason": f"第{index}条实际结算记录格式无效"}
        timestamp = event.get("timestamp_ms")
        rate = event.get("funding_rate")
        symbol = event.get("symbol")
        if symbol is not None:
            if not isinstance(symbol, str) or not symbol.strip():
                return {"status": "error", "reason": f"第{index}条实际结算交易对无效"}
            normalized_symbol = symbol.strip().upper()
            if expected_symbol is None:
                expected_symbol = normalized_symbol
            elif normalized_symbol != expected_symbol:
                return {"status": "error", "reason": "预测误差评估不能混合多个交易对"}
        if (
            isinstance(timestamp, bool)
            or not isinstance(timestamp, int)
            or timestamp <= 0
            or not _finite(rate)
            or abs(float(rate)) > 0.05
            or timestamp in actual_by_time
        ):
            return {"status": "error", "reason": f"第{index}条实际结算时间重复或数据无效"}
        actual_by_time[timestamp] = float(rate)

    matched = []
    unmatched_forecasts = 0
    forecast_targets = set()
    seen_forecasts = set()
    for index, forecast in enumerate(forecast_snapshots):
        if not isinstance(forecast, dict):
            return {"status": "error", "reason": f"第{index}条预测快照格式无效"}
        target_time = forecast.get("target_funding_time_ms")
        forecast_time = forecast.get("forecast_timestamp_ms")
        predicted = forecast.get("predicted_funding_rate")
        source = forecast.get("source")
        symbol = forecast.get("symbol")
        if symbol is not None:
            if not isinstance(symbol, str) or not symbol.strip():
                return {"status": "error", "reason": f"第{index}条预测交易对无效"}
            normalized_symbol = symbol.strip().upper()
            if expected_symbol is None:
                expected_symbol = normalized_symbol
            elif normalized_symbol != expected_symbol:
                return {"status": "error", "reason": "预测误差评估不能混合多个交易对"}
        if (
            isinstance(target_time, bool)
            or not isinstance(target_time, int)
            or target_time <= 0
            or isinstance(forecast_time, bool)
            or not isinstance(forecast_time, int)
            or forecast_time <= 0
            or forecast_time >= target_time
            or not _finite(predicted)
            or abs(float(predicted)) > 0.05
            or not isinstance(source, str)
            or not source.strip()
        ):
            return {"status": "error", "reason": f"第{index}条预测快照时间、费率或来源无效"}
        identity = (target_time, forecast_time, source.strip())
        if identity in seen_forecasts:
            return {"status": "error", "reason": "预测快照输入存在重复记录"}
        seen_forecasts.add(identity)
        forecast_targets.add(target_time)
        if target_time not in actual_by_time:
            unmatched_forecasts += 1
            continue
        matched.append({
            "target_time": target_time,
            "forecast_time": forecast_time,
            "predicted": float(predicted),
            "source": source.strip(),
            "actual": actual_by_time[target_time],
            "absolute_error": abs(float(predicted) - actual_by_time[target_time]),
        })

    unmatched_actuals = sum(
        1 for timestamp in actual_by_time if timestamp not in forecast_targets
    )
    by_source = defaultdict(list)
    for row in matched:
        by_source[row["source"]].append(row)

    return {
        "status": "success" if matched else "insufficient_data",
        "metrics": {
            **_metrics(matched),
            "unique_target_count": len({row["target_time"] for row in matched}),
            "forecast_snapshot_count": len(matched),
        },
        "by_source": {
            source: {
                **_metrics(rows),
                "unique_target_count": len({row["target_time"] for row in rows}),
                "forecast_snapshot_count": len(rows),
            }
            for source, rows in sorted(by_source.items())
        },
        "matched_events": [
            {
                "target_funding_time_ms": row["target_time"],
                "forecast_timestamp_ms": row["forecast_time"],
                "lead_time_hours": (row["target_time"] - row["forecast_time"]) / 3_600_000,
                "source": row["source"],
                "predicted_funding_rate": row["predicted"],
                "actual_funding_rate": row["actual"],
                "absolute_error": row["absolute_error"],
            }
            for row in matched
        ],
        "unmatched_forecast_count": unmatched_forecasts,
        "unmatched_actual_count": unmatched_actuals,
        "warning": (
            "每个预测快照均单独计样本；同一结算事件多次预测会重复计权。"
            "样本量较小时指标不稳定，不代表未来准确率。"
        ),
    }

def _evaluate_stored_funding_forecast_accuracy(
    history_store,
    symbol,
    *,
    start_time_ms,
    end_time_ms,
):
    """直接从SQLite读取目标结算区间内的预测快照与实际费率并评估。"""
    if (
        isinstance(start_time_ms, bool)
        or not isinstance(start_time_ms, int)
        or start_time_ms <= 0
        or isinstance(end_time_ms, bool)
        or not isinstance(end_time_ms, int)
        or end_time_ms < start_time_ms
    ):
        return {"status": "error", "reason": "预测准确率评估时间范围无效"}
    try:
        forecasts = history_store.load_forecast_snapshots(
            symbol,
            start_time_ms=1,
            end_time_ms=end_time_ms,
            target_start_time_ms=start_time_ms,
            target_end_time_ms=end_time_ms,
        )
        actuals = [
            {**event, "symbol": symbol.strip().upper()}
            for event in history_store.load_settlement_events(
                symbol,
                start_time_ms=start_time_ms,
                end_time_ms=end_time_ms,
            )
        ]
    except (ValueError, RuntimeError, sqlite3.Error) as exc:
        return {"status": "error", "reason": str(exc)}
    return evaluate_funding_forecast_accuracy(forecasts, actuals)




def evaluate_stored_funding_forecast_accuracy(
    history_store,
    symbol,
    *,
    start_time_ms,
    end_time_ms,
    activity_lock_database=DEFAULT_ACTIVITY_LOCK_DATABASE,
):
    """在读取预测与实际结算记录期间登记跨进程研究租约。"""
    with activity_lease(
        activity_lock_database,
        "funding-forecast-accuracy-research",
    ):
        return _evaluate_stored_funding_forecast_accuracy(
            history_store,
            symbol,
            start_time_ms=start_time_ms,
            end_time_ms=end_time_ms,
        )
