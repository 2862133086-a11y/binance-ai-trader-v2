"""资金费率下一期预测的研究基线。

该模块使用历史已结算费率的EWMA统计基线，不把最近一次费率直接当成预测。
输出必须经过样本外误差评估；当前不具备自动交易资格。
"""
import math
import statistics


MAX_ABS_FUNDING_RATE = 0.05
SOURCE = "ewma_baseline_v1"


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _timestamp(value):
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 9_223_372_036_854_775_807


def predict_next_funding_rate_ewma(
    *,
    symbol,
    history,
    forecast_timestamp_ms,
    target_funding_time_ms,
    funding_interval_hours,
    half_life_periods=3.0,
    min_samples=5,
    max_samples=50,
    max_history_age_intervals=3.0,
):
    """生成一个结算事件的EWMA研究预测快照。

    history 项必须包含 timestamp_ms 和 funding_rate，且所有实际结算时间
    必须早于 forecast_timestamp_ms。该函数只预测 target_funding_time_ms
    对应的一次结算，不会向后重复外推多个周期。
    """
    if not isinstance(symbol, str) or not symbol.strip() or not symbol.isalnum() or len(symbol) > 30:
        return {"status": "hold", "reason": "交易对名称无效"}
    symbol = symbol.strip().upper()
    if not _timestamp(forecast_timestamp_ms) or not _timestamp(target_funding_time_ms):
        return {"status": "hold", "reason": "预测时间戳无效"}
    if target_funding_time_ms <= forecast_timestamp_ms:
        return {"status": "hold", "reason": "目标结算时间必须晚于预测时间"}
    if not _finite(funding_interval_hours) or not 0 < funding_interval_hours <= 24:
        return {"status": "hold", "reason": "实际资金费结算间隔无效"}
    interval_ms = int(funding_interval_hours * 3_600_000)
    if interval_ms <= 0:
        return {"status": "hold", "reason": "资金费结算间隔换算无效"}
    if target_funding_time_ms - forecast_timestamp_ms > interval_ms + 60_000:
        return {"status": "hold", "reason": "EWMA基线只预测下一次结算，不向后重复外推多个周期"}
    if not _finite(half_life_periods) or not 0.25 <= half_life_periods <= 100:
        return {"status": "hold", "reason": "EWMA半衰期参数无效"}
    if (
        isinstance(min_samples, bool)
        or not isinstance(min_samples, int)
        or not 3 <= min_samples <= 50
        or isinstance(max_samples, bool)
        or not isinstance(max_samples, int)
        or not min_samples <= max_samples <= 200
    ):
        return {"status": "hold", "reason": "历史样本数量参数无效"}
    if (
        not _finite(max_history_age_intervals)
        or not 1 <= max_history_age_intervals <= 10
    ):
        return {"status": "hold", "reason": "历史数据最大年龄参数无效"}
    if not isinstance(history, list):
        return {"status": "hold", "reason": "历史资金费率必须为列表"}

    normalized = []
    previous_timestamp = 0
    for index, item in enumerate(history):
        if not isinstance(item, dict):
            return {"status": "hold", "reason": f"第{index}条历史记录格式无效"}
        timestamp = item.get("timestamp_ms")
        rate = item.get("funding_rate")
        if not _timestamp(timestamp) or timestamp <= previous_timestamp:
            return {"status": "hold", "reason": f"第{index}条历史时间无效或未按序排列"}
        if timestamp >= forecast_timestamp_ms:
            return {"status": "hold", "reason": f"第{index}条历史数据不早于预测时间，拒绝前视数据"}
        if not _finite(rate) or abs(float(rate)) > MAX_ABS_FUNDING_RATE:
            return {"status": "hold", "reason": f"第{index}条历史资金费率无效"}
        normalized.append((timestamp, float(rate)))
        previous_timestamp = timestamp

    if len(normalized) < min_samples:
        return {"status": "hold", "reason": "历史样本不足，不能生成资金费率预测"}
    normalized = normalized[-max_samples:]
    latest_timestamp = normalized[-1][0]
    if forecast_timestamp_ms - latest_timestamp > interval_ms * max_history_age_intervals:
        return {"status": "hold", "reason": "最新历史资金费率数据过期"}

    rates = [rate for _, rate in normalized]
    median = statistics.median(rates)
    mad = statistics.median(abs(rate - median) for rate in rates)
    if mad > 0:
        robust_band = 3.0 * 1.4826 * mad
        rates = [
            min(max(rate, median - robust_band), median + robust_band)
            for rate in rates
        ]

    decay = math.log(2.0) / float(half_life_periods)
    weights = [
        math.exp(-decay * ((latest_timestamp - timestamp) / interval_ms))
        for timestamp, _ in normalized
    ]
    weight_sum = math.fsum(weights)
    if not math.isfinite(weight_sum) or weight_sum <= 0:
        return {"status": "hold", "reason": "EWMA权重计算无效"}
    prediction = math.fsum(
        rate * weight for rate, weight in zip(rates, weights)
    ) / weight_sum
    variance = math.fsum(
        weight * (rate - prediction) ** 2
        for rate, weight in zip(rates, weights)
    ) / weight_sum
    standard_deviation = math.sqrt(max(0.0, variance))
    if (
        not math.isfinite(prediction)
        or abs(prediction) > MAX_ABS_FUNDING_RATE
        or not math.isfinite(standard_deviation)
    ):
        return {"status": "hold", "reason": "EWMA预测结果超出安全范围"}

    forecast = {
        "symbol": symbol,
        "forecast_timestamp_ms": forecast_timestamp_ms,
        "timestamp_ms": forecast_timestamp_ms,
        "target_funding_time_ms": target_funding_time_ms,
        "predicted_funding_rate": prediction,
        "source": SOURCE,
    }
    return {
        "status": "success",
        "model": SOURCE,
        "forecast": forecast,
        "metrics": {
            "sample_count": len(rates),
            "latest_history_timestamp_ms": latest_timestamp,
            "weighted_standard_deviation": standard_deviation,
            "half_life_periods": float(half_life_periods),
        },
        "warning": (
            "这是历史资金费率EWMA研究基线，尚未经过完整样本外校准；"
            "不能单独作为自动交易依据，也不能预测多个未来结算周期。"
        ),
    }

def predict_and_store_next_funding_rate_ewma(history_store, **kwargs):
    """生成并持久化下一期EWMA预测；存储失败时不返回可用预测状态。"""
    result = predict_next_funding_rate_ewma(**kwargs)
    if result.get("status") != "success":
        return result
    forecast = result["forecast"]
    try:
        stored = history_store.record_forecast_snapshot(
            symbol=forecast["symbol"],
            forecast_timestamp_ms=forecast["forecast_timestamp_ms"],
            target_funding_time_ms=forecast["target_funding_time_ms"],
            predicted_funding_rate=forecast["predicted_funding_rate"],
            source=forecast["source"],
        )
    except Exception as exc:
        return {
            "status": "hold",
            "reason": f"预测快照持久化失败：{exc}",
            "model": SOURCE,
        }
    return {**result, "stored": stored}

