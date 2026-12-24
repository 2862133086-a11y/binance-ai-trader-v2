"""资金费率预测误差评估。

只比较预测时间早于目标结算时间的预测快照与真实结算值。
同一结算事件选取入场/结算前最新的预测快照，避免重复快照重复计权。
"""
import math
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
    """按目标结算时间对齐预测与实际资金费率，并按来源输出误差指标。"""
    if not isinstance(forecast_snapshots, list) or not isinstance(actual_settlements, list):
        return {"status": "error", "reason": "预测快照和实际结算数据必须为列表"}

    actual_by_time = {}
    for index, event in enumerate(actual_settlements):
        if not isinstance(event, dict):
            return {"status": "error", "reason": f"第{index}条实际结算记录格式无效"}
        timestamp = event.get("timestamp_ms")
        rate = event.get("funding_rate")
        if (
            isinstance(timestamp, bool)
            or not isinstance(timestamp, int)
            or timestamp <= 0
            or not _finite(rate)
            or timestamp in actual_by_time
        ):
            return {"status": "error", "reason": f"第{index}条实际结算时间重复或数据无效"}
        actual_by_time[timestamp] = float(rate)

    latest_by_target = {}
    for index, forecast in enumerate(forecast_snapshots):
        if not isinstance(forecast, dict):
            return {"status": "error", "reason": f"第{index}条预测快照格式无效"}
        target_time = forecast.get("target_funding_time_ms")
        forecast_time = forecast.get("forecast_timestamp_ms")
        predicted = forecast.get("predicted_funding_rate")
        source = forecast.get("source")
        if (
            isinstance(target_time, bool)
            or not isinstance(target_time, int)
            or target_time <= 0
            or isinstance(forecast_time, bool)
            or not isinstance(forecast_time, int)
            or forecast_time <= 0
            or forecast_time >= target_time
            or not _finite(predicted)
            or not isinstance(source, str)
            or not source.strip()
        ):
            return {"status": "error", "reason": f"第{index}条预测快照时间、费率或来源无效"}
        current = latest_by_target.get(target_time)
        candidate = {
            "target_time": target_time,
            "forecast_time": forecast_time,
            "predicted": float(predicted),
            "source": source.strip(),
        }
        if current is None or forecast_time > current["forecast_time"]:
            latest_by_target[target_time] = candidate
        elif forecast_time == current["forecast_time"] and (
            float(predicted) != current["predicted"] or source.strip() != current["source"]
        ):
            return {"status": "error", "reason": "同一结算事件存在同时间但互相冲突的预测"}

    matched = []
    unmatched_forecasts = 0
    for target_time, forecast in sorted(latest_by_target.items()):
        if target_time not in actual_by_time:
            unmatched_forecasts += 1
            continue
        matched.append({
            **forecast,
            "actual": actual_by_time[target_time],
            "absolute_error": abs(forecast["predicted"] - actual_by_time[target_time]),
        })

    unmatched_actuals = sum(
        1 for timestamp in actual_by_time if timestamp not in latest_by_target
    )
    by_source = defaultdict(list)
    for row in matched:
        by_source[row["source"]].append(row)

    return {
        "status": "success" if matched else "insufficient_data",
        "metrics": _metrics(matched),
        "by_source": {
            source: _metrics(rows)
            for source, rows in sorted(by_source.items())
        },
        "matched_events": [
            {
                "target_funding_time_ms": row["target_time"],
                "forecast_timestamp_ms": row["forecast_time"],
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
            "预测误差统计依赖输入的历史预测快照完整且无未来数据；"
            "样本量较小时指标不稳定，不代表未来准确率。"
        ),
    }
