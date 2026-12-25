"""资金费率多基线时间顺序比较与分层评估（仅研究）。"""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime, timezone
from statistics import median

MAX_ROWS = 200_000
MODEL_NAMES = ("last_observation", "rolling_mean", "rolling_median", "ewma")


def _number(value, name):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be finite")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be finite") from None
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


def _score(pairs):
    if not pairs:
        return {"count": 0, "mae": None, "rmse": None, "mean_error": None,
                "direction_accuracy_percent": None}
    errors = [prediction - actual for prediction, actual in pairs]
    directional = [(prediction > 0) == (actual > 0)
                   for prediction, actual in pairs if actual != 0]
    return {
        "count": len(pairs),
        "mae": math.fsum(abs(error) for error in errors) / len(errors),
        "rmse": math.sqrt(math.fsum(error * error for error in errors) / len(errors)),
        "mean_error": math.fsum(errors) / len(errors),
        "direction_accuracy_percent": (
            100 * sum(directional) / len(directional) if directional else None
        ),
    }


def _forecasts(history, half_life):
    values = [value for _, value in history]
    decay = math.log(2.0) / half_life
    weights = [math.exp(-decay * (len(values) - 1 - index))
               for index in range(len(values))]
    return {
        "last_observation": values[-1],
        "rolling_mean": math.fsum(values) / len(values),
        "rolling_median": median(values),
        "ewma": math.fsum(v * w for v, w in zip(values, weights)) / math.fsum(weights),
    }


def compare_funding_forecast_models(
    settlements, *, min_train=20, window=50, ewma_half_life=5.0,
    start_timestamp_ms=None, end_timestamp_ms=None,
):
    """对每期结算做 expanding walk-forward；只用目标期之前的历史费率。

    每行必须含 timestamp_ms、funding_rate；可选 symbol、regime。
    按UTC年份和输入的点时市场状态分层，不进行模型自动选择或交易。
    """
    if not isinstance(settlements, list) or not 1 <= len(settlements) <= MAX_ROWS:
        raise ValueError("settlements must be a non-empty bounded list")
    if isinstance(min_train, bool) or not isinstance(min_train, int) or min_train < 5:
        raise ValueError("min_train must be >= 5")
    if isinstance(window, bool) or not isinstance(window, int) or not min_train <= window <= 1000:
        raise ValueError("window must be between min_train and 1000")
    half_life = _number(ewma_half_life, "ewma_half_life")
    if not 0.25 <= half_life <= 1000:
        raise ValueError("ewma_half_life out of range")
    for value, name in ((start_timestamp_ms, "start_timestamp_ms"),
                        (end_timestamp_ms, "end_timestamp_ms")):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value <= 0):
            raise ValueError(f"{name} invalid")
    if start_timestamp_ms and end_timestamp_ms and start_timestamp_ms > end_timestamp_ms:
        raise ValueError("time range is reversed")

    rows, previous, symbol = [], 0, None
    for index, row in enumerate(settlements):
        if not isinstance(row, dict):
            raise ValueError(f"settlement {index} invalid")
        ts = row.get("timestamp_ms")
        if isinstance(ts, bool) or not isinstance(ts, int) or ts <= previous:
            raise ValueError("timestamps must be strictly increasing")
        rate = _number(row.get("funding_rate"), "funding_rate")
        if abs(rate) > 0.05:
            raise ValueError("funding_rate out of range")
        current_symbol = row.get("symbol")
        if current_symbol is not None:
            if not isinstance(current_symbol, str) or not current_symbol.strip():
                raise ValueError("symbol invalid")
            current_symbol = current_symbol.strip().upper()
            if symbol is None:
                symbol = current_symbol
            elif symbol != current_symbol:
                raise ValueError("mixed symbols are not allowed")
        regime = row.get("regime", "unclassified")
        if not isinstance(regime, str) or not regime.strip() or len(regime) > 80:
            raise ValueError("regime invalid")
        rows.append((ts, rate, regime.strip()))
        previous = ts

    by_model = {name: [] for name in MODEL_NAMES}
    yearly = {name: defaultdict(list) for name in MODEL_NAMES}
    regimes = {name: defaultdict(list) for name in MODEL_NAMES}
    first_test = last_test = None
    for index in range(min_train, len(rows)):
        ts, actual, regime = rows[index]
        if start_timestamp_ms is not None and ts < start_timestamp_ms:
            continue
        if end_timestamp_ms is not None and ts > end_timestamp_ms:
            break
        history = [(t, rate) for t, rate, _ in rows[max(0, index-window):index]]
        forecasts = _forecasts(history, half_life)
        year = str(datetime.fromtimestamp(ts / 1000, tz=timezone.utc).year)
        for model, prediction in forecasts.items():
            pair = (prediction, actual)
            by_model[model].append(pair)
            yearly[model][year].append(pair)
            regimes[model][regime].append(pair)
        first_test = ts if first_test is None else first_test
        last_test = ts

    if first_test is None:
        return {"status": "insufficient_data", "evaluated_settlements": 0,
                "trading_authorized": False}
    metrics = {model: _score(pairs) for model, pairs in by_model.items()}
    ranked = sorted(MODEL_NAMES, key=lambda model: (metrics[model]["mae"], model))
    return {
        "status": "success", "method": "expanding_walk_forward_prior_settlements_only",
        "symbol": symbol, "input_observations": len(rows),
        "evaluated_settlements": len(by_model[MODEL_NAMES[0]]),
        "first_test_timestamp_ms": first_test, "last_test_timestamp_ms": last_test,
        "window": window, "ewma_half_life": half_life,
        "models": metrics, "ranked_by_mae": ranked,
        "by_utc_year": {model: {key: _score(value) for key, value in sorted(groups.items())}
                        for model, groups in yearly.items()},
        "by_regime": {model: {key: _score(value) for key, value in sorted(groups.items())}
                      for model, groups in regimes.items()},
        "automatic_model_selection": False, "automatic_model_update": False,
        "trading_authorized": False,
        "warning": "这是四种简单基线的历史时间顺序比较，不代表多年份真实数据已覆盖；年份/状态样本量必须单独审查。排名不自动选模、不改预测器，也不授权交易。",
    }
