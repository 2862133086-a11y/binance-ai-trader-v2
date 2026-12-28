"""山寨币异常波动研究模块。

只识别异动、冲高衰竭和潜在反转，不生成可直接执行的交易信号。
反转观察结果仍必须经过 TradingEngine 和做空专项风控审核。
"""

import math
from statistics import median

from backend.market_data.data_validator import validate_kline


def _valid_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _validate_configuration(
    lookback,
    volume_period,
    pump_return_threshold,
    volume_surge_threshold,
    early_move_threshold,
    early_volume_surge_threshold,
    exhaustion_wick_ratio,
    exhaustion_close_location,
    rolling_volume_surge_threshold,
):
    if (
        isinstance(lookback, bool)
        or not isinstance(lookback, int)
        or lookback < 2
    ):
        raise ValueError("lookback必须是至少2的整数")

    if (
        isinstance(volume_period, bool)
        or not isinstance(volume_period, int)
        or volume_period < 3
    ):
        raise ValueError("volume_period必须是至少3的整数")

    for name, value in (
        ("pump_return_threshold", pump_return_threshold),
        ("volume_surge_threshold", volume_surge_threshold),
        ("early_move_threshold", early_move_threshold),
        ("early_volume_surge_threshold", early_volume_surge_threshold),
        ("exhaustion_wick_ratio", exhaustion_wick_ratio),
        ("exhaustion_close_location", exhaustion_close_location),
        ("rolling_volume_surge_threshold", rolling_volume_surge_threshold),
    ):
        if not _valid_number(value):
            raise ValueError(f"{name}必须是有限数字")

    if not 0 < pump_return_threshold < 5:
        raise ValueError("pump_return_threshold必须在0和5之间")

    if volume_surge_threshold <= 1:
        raise ValueError("volume_surge_threshold必须大于1")

    if (
        not 0 < early_move_threshold < pump_return_threshold
        or early_volume_surge_threshold <= 1
        or early_volume_surge_threshold >= volume_surge_threshold
    ):
        raise ValueError(
            "早期异动阈值必须低于泵升阈值，成交量阈值必须介于1和泵升量阈值之间"
        )

    if not 0 < exhaustion_wick_ratio < 1:
        raise ValueError("exhaustion_wick_ratio必须在0和1之间")

    if not 0 < exhaustion_close_location < 1:
        raise ValueError("exhaustion_close_location必须在0和1之间")

    if rolling_volume_surge_threshold <= 1:
        raise ValueError("rolling_volume_surge_threshold必须大于1")


def _moving_average_deviation(klines, latest_close):
    """Return a capped, direction-aware score for distance from closed-candle MAs.

    MA20/50/100 each contribute equally to a 15-point factor. Their saturation
    thresholds are 5%, 8%, and 12%, respectively. Missing longer windows are
    omitted and the available weights are renormalized.
    """
    thresholds = ((20, 5.0), (50, 8.0), (100, 12.0))
    deviations = {}
    normalized_scores = []

    for period, saturation_percent in thresholds:
        if len(klines) < period:
            continue
        average = math.fsum(
            float(candle["close"]) for candle in klines[-period:]
        ) / period
        if not math.isfinite(average) or average <= 0:
            continue
        deviation_percent = (latest_close / average - 1.0) * 100.0
        if not math.isfinite(deviation_percent):
            continue
        normalized = min(abs(deviation_percent) / saturation_percent, 1.0)
        component_score = normalized * 5.0
        direction = (
            "above" if deviation_percent > 0
            else "below" if deviation_percent < 0
            else "at"
        )
        deviations[f"MA{period}"] = {
            "value": round(average, 8),
            "deviation_percent": round(deviation_percent, 4),
            "direction": direction,
            "score": round(component_score, 2),
            "max_score": 5.0,
        }
        normalized_scores.append(normalized)

    score = (
        math.fsum(normalized_scores) / len(normalized_scores) * 15.0
        if normalized_scores else 0.0
    )
    return round(min(15.0, max(0.0, score)), 2), deviations


def analyze_altcoin_anomaly(
    klines,
    lookback=12,
    volume_period=20,
    pump_return_threshold=0.20,
    volume_surge_threshold=3.0,
    early_move_threshold=0.08,
    early_volume_surge_threshold=2.0,
    exhaustion_wick_ratio=0.45,
    exhaustion_close_location=0.35,
    rolling_volume_change_ratio=None,
    rolling_volume_surge_threshold=3.0,
):
    """识别山寨币放量急涨、冲高衰竭和潜在反转。

    参数：
    - klines：按时间升序排列的已收盘OHLCV字典列表。
    - lookback：用于计算急涨幅度的最近K线数量。
    - volume_period：泵升窗口之前的成交量基准周期。
    - pump_return_threshold：窗口内最高价相对窗口前收盘价的涨幅阈值。
    - volume_surge_threshold：泵升窗口平均成交量相对历史中位数的倍数。
    - exhaustion_wick_ratio：上影线占整根K线振幅的最低比例。
    - exhaustion_close_location：收盘价处于K线振幅下方的比例阈值。

    输出仅用于研究和预警，不代表上涨/下跌概率，也不授权自动做空。
    """
    _validate_configuration(
        lookback,
        volume_period,
        pump_return_threshold,
        volume_surge_threshold,
        early_move_threshold,
        early_volume_surge_threshold,
        exhaustion_wick_ratio,
        exhaustion_close_location,
        rolling_volume_surge_threshold,
    )

    required_count = lookback + volume_period + 1
    if not isinstance(klines, list) or len(klines) < required_count:
        return {
            "status": "insufficient_data",
            "stage": "unknown",
            "reason": f"至少需要{required_count}根已收盘K线",
            "short_executable": False,
        }

    for index, candle in enumerate(klines):
        if not validate_kline(candle):
            return {
                "status": "error",
                "stage": "invalid_data",
                "reason": f"第{index}根K线OHLCV数据无效",
                "short_executable": False,
            }

    timestamp_presence = [
        ("open_time" in candle, "close_time" in candle)
        for candle in klines
    ]
    if any(any(fields) for fields in timestamp_presence):
        if not all(all(fields) for fields in timestamp_presence):
            return {
                "status": "error",
                "stage": "invalid_data",
                "reason": "K线时间戳字段不完整",
                "short_executable": False,
            }

        previous_open_time = None
        previous_close_time = None
        for index, candle in enumerate(klines):
            open_time = candle["open_time"]
            close_time = candle["close_time"]
            if (
                not _valid_number(open_time)
                or not _valid_number(close_time)
                or open_time < 0
                or close_time <= open_time
                or (
                    previous_open_time is not None
                    and open_time <= previous_open_time
                )
                or (
                    previous_close_time is not None
                    and open_time <= previous_close_time
                )
            ):
                return {
                    "status": "error",
                    "stage": "invalid_data",
                    "reason": f"第{index}根K线时间戳重复、倒退或区间重叠",
                    "short_executable": False,
                }
            previous_open_time = open_time
            previous_close_time = close_time

    recent = klines[-lookback:]
    reference_close = float(klines[-lookback - 1]["close"])
    if reference_close <= 0:
        return {
            "status": "error",
            "stage": "invalid_data",
            "reason": "泵升窗口参考收盘价无效",
            "short_executable": False,
        }

    baseline = [
        float(item["volume"])
        for item in klines[
            -(lookback + volume_period + 1):-lookback - 1
        ]
    ]
    baseline_volume = median(baseline)
    if not math.isfinite(baseline_volume) or baseline_volume <= 0:
        return {
            "status": "insufficient_data",
            "stage": "unknown",
            "reason": "历史成交量基准为零或无效",
            "short_executable": False,
        }

    try:
        recent_volume = math.fsum(
            float(item["volume"])
            for item in recent
        ) / lookback
        volume_surge = recent_volume / baseline_volume

        peak_price = max(float(item["high"]) for item in recent)
        pump_return = peak_price / reference_close - 1.0
    except (ArithmeticError, OverflowError, ValueError):
        return {
            "status": "error",
            "stage": "invalid_data",
            "reason": "异动指标计算溢出或无效",
            "short_executable": False,
        }

    if not all(
        math.isfinite(value)
        for value in (
            recent_volume,
            volume_surge,
            peak_price,
            pump_return,
        )
    ):
        return {
            "status": "error",
            "stage": "invalid_data",
            "reason": "异动指标计算结果不是有限数字",
            "short_executable": False,
        }

    latest = klines[-1]
    latest_open = float(latest["open"])
    latest_high = float(latest["high"])
    latest_low = float(latest["low"])
    latest_close = float(latest["close"])
    latest_range = latest_high - latest_low

    if latest_range > 0:
        upper_wick_ratio = (
            latest_high - max(latest_open, latest_close)
        ) / latest_range
        close_location = (
            latest_close - latest_low
        ) / latest_range
    else:
        upper_wick_ratio = 0.0
        close_location = 0.5

    previous = klines[-2]
    previous_low = float(previous["low"])
    previous_close = float(previous["close"])

    early_move_detected = (
        pump_return >= early_move_threshold
        and volume_surge >= early_volume_surge_threshold
    )
    pump_detected = (
        pump_return >= pump_return_threshold
        and volume_surge >= volume_surge_threshold
    )

    exhaustion_signal = (
        upper_wick_ratio >= exhaustion_wick_ratio
        or close_location <= exhaustion_close_location
        or (
            latest_close < previous_close
            and volume_surge >= volume_surge_threshold
        )
    )

    reversal_confirmed = (
        pump_detected
        and latest_close < previous_low
        and latest_close < latest_open
        and latest_close < previous_close
        and volume_surge >= 1.0
    )

    if reversal_confirmed:
        stage = "reversal_confirmed"
    elif pump_detected and exhaustion_signal:
        stage = "exhaustion_watch"
    elif pump_detected:
        stage = "pump_detected"
    elif early_move_detected:
        stage = "early_watch"
    else:
        stage = "normal"

    price_score = min(
        20.0,
        max(0.0, pump_return / pump_return_threshold * 20.0),
    )
    volume_score = min(
        20.0,
        max(
            0.0,
            (volume_surge - 1.0)
            / (volume_surge_threshold - 1.0)
            * 20.0,
        ),
    )
    if (
        isinstance(rolling_volume_change_ratio, bool)
        or not isinstance(rolling_volume_change_ratio, (int, float))
        or not math.isfinite(rolling_volume_change_ratio)
        or rolling_volume_change_ratio < 0
    ):
        rolling_volume_change_ratio = None
    rolling_volume_score = (
        min(
            20.0,
            max(
                0.0,
                (rolling_volume_change_ratio - 1.0)
                / (rolling_volume_surge_threshold - 1.0)
                * 20.0,
            ),
        )
        if rolling_volume_change_ratio is not None
        else 0.0
    )
    early_score = 10.0 if early_move_detected and not pump_detected else 0.0
    exhaustion_score = (
        15.0 if pump_detected and exhaustion_signal else 0.0
    )
    reversal_score = 15.0 if reversal_confirmed else 0.0
    moving_average_score, moving_average_deviations = (
        _moving_average_deviation(klines, latest_close)
    )
    score = round(
        min(
            100.0,
            price_score
            + volume_score
            + rolling_volume_score
            + early_score
            + exhaustion_score
            + reversal_score
            + moving_average_score,
        ),
        2,
    )

    return {
        "status": "success",
        "stage": stage,
        "anomaly_score": score,
        "pump_return": round(pump_return, 6),
        "volume_surge": round(volume_surge, 4),
        "rolling_volume_change_ratio": (
            round(rolling_volume_change_ratio, 4)
            if rolling_volume_change_ratio is not None else None
        ),
        "score_components": {
            "price": round(price_score, 2),
            "short_term_volume": round(volume_score, 2),
            "rolling_24h_volume": round(rolling_volume_score, 2),
            "early": round(early_score, 2),
            "exhaustion": round(exhaustion_score, 2),
            "reversal": round(reversal_score, 2),
            "moving_average_deviation": moving_average_score,
        },
        "moving_average_deviation": {
            "score": moving_average_score,
            "max_score": 15.0,
            "averages": moving_average_deviations,
        },
        "upper_wick_ratio": round(upper_wick_ratio, 4),
        "close_location": round(close_location, 4),
        "early_move_detected": early_move_detected,
        "pump_detected": pump_detected,
        "exhaustion_signal": bool(exhaustion_signal and pump_detected),
        "reversal_confirmed": reversal_confirmed,
        "short_executable": False,
        "warning": (
            "反转确认仅是研究预警，不能单独作为做空依据；"
            "仍须通过趋势、结构、流动性、波动率和做空专项审核。"
        ),
    }
