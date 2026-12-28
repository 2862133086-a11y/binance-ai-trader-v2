"""无未来数据的历史市场环境识别与交易归因。"""

import math
import statistics


# Bump whenever classifier logic or its production default parameters change.
MARKET_REGIME_VERSION = "market_regime_v1"


def _valid_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _validate_klines(klines):
    if not isinstance(klines, list) or not klines:
        raise ValueError("K线数据必须是非空列表")
    if len(klines) > 200000:
        raise ValueError("K线数量超过分析上限")

    normalized = []
    for index, candle in enumerate(klines):
        if not isinstance(candle, dict):
            raise ValueError(f"第{index + 1}根K线格式无效")
        values = [candle.get(key) for key in ("open", "high", "low", "close")]
        if not all(_valid_number(value) for value in values):
            raise ValueError(f"第{index + 1}根K线价格无效")
        open_price, high, low, close = map(float, values)
        if min(values) <= 0 or high < max(open_price, close, low):
            raise ValueError(f"第{index + 1}根K线价格关系无效")
        if low > min(open_price, close, high):
            raise ValueError(f"第{index + 1}根K线价格关系无效")
        normalized.append({
            "high": high,
            "low": low,
            "close": close,
        })
    return normalized


def classify_market_regimes(
    klines,
    fast_period=20,
    slow_period=50,
    atr_period=14,
    volatility_lookback=50,
    trend_threshold=0.005,
    volatility_multiplier=1.5,
):
    """按每根已收盘K线当时可见的数据识别趋势和波动环境。

    波动基准只使用当前K线之前的ATR比例中位数，避免向前看。
    返回与输入K线一一对应的标签；预热不足的区间标记为 warmup。
    """
    for name, value in (
        ("fast_period", fast_period),
        ("slow_period", slow_period),
        ("atr_period", atr_period),
        ("volatility_lookback", volatility_lookback),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{name}必须是正整数")
    if fast_period >= slow_period:
        raise ValueError("fast_period必须小于slow_period")
    if volatility_lookback < 2:
        raise ValueError("volatility_lookback不能小于2")
    if not _valid_number(trend_threshold) or not 0 <= trend_threshold < 1:
        raise ValueError("trend_threshold必须在0到1之间")
    if (
        not _valid_number(volatility_multiplier)
        or volatility_multiplier <= 1
    ):
        raise ValueError("volatility_multiplier必须大于1")

    candles = _validate_klines(klines)
    closes = [item["close"] for item in candles]
    true_ranges = []
    for index, candle in enumerate(candles):
        previous_close = (
            closes[index - 1] if index > 0 else candle["close"]
        )
        true_ranges.append(max(
            candle["high"] - candle["low"],
            abs(candle["high"] - previous_close),
            abs(candle["low"] - previous_close),
        ))

    atr_ratios = [None] * len(candles)
    for index in range(atr_period - 1, len(candles)):
        atr = math.fsum(
            true_ranges[index - atr_period + 1:index + 1]
        ) / atr_period
        ratio = atr / closes[index]
        if not math.isfinite(ratio):
            raise ValueError("ATR比例计算结果无效")
        atr_ratios[index] = ratio

    regimes = []
    counts = {}
    for index in range(len(candles)):
        if (
            index < slow_period - 1
            or atr_ratios[index] is None
            or index < atr_period - 1 + volatility_lookback
        ):
            item = {
                "index": index,
                "regime": "warmup",
                "trend": "unknown",
                "volatility": "unknown",
                "atr_ratio": atr_ratios[index],
            }
        else:
            fast_ma = math.fsum(closes[index - fast_period + 1:index + 1]) / fast_period
            slow_ma = math.fsum(closes[index - slow_period + 1:index + 1]) / slow_period
            trend_strength = fast_ma / slow_ma - 1

            if trend_strength >= trend_threshold:
                trend = "bullish"
            elif trend_strength <= -trend_threshold:
                trend = "bearish"
            else:
                trend = "sideways"

            baseline_values = atr_ratios[
                index - volatility_lookback:index
            ]
            if any(value is None for value in baseline_values):
                raise ValueError("波动率历史基准数据不足")
            baseline = statistics.median(baseline_values)
            current_ratio = atr_ratios[index]
            if baseline <= 0:
                volatility = "normal"
            elif current_ratio >= baseline * volatility_multiplier:
                volatility = "high"
            elif current_ratio <= baseline / volatility_multiplier:
                volatility = "low"
            else:
                volatility = "normal"

            regime = f"{trend}_{volatility}"
            item = {
                "index": index,
                "regime": regime,
                "trend": trend,
                "volatility": volatility,
                "atr_ratio": round(current_ratio, 10),
                "trend_strength": round(trend_strength, 10),
                "volatility_baseline": round(baseline, 10),
            }

        regimes.append(item)
        counts[item["regime"]] = counts.get(item["regime"], 0) + 1

    return {
        "status": "success",
        "classifier_version": MARKET_REGIME_VERSION,
        "candles": len(candles),
        "classified_candles": len(candles) - counts.get("warmup", 0),
        "regime_counts": counts,
        "regimes": regimes,
        "lookahead_safe": True,
        "method": {
            "fast_period": fast_period,
            "slow_period": slow_period,
            "atr_period": atr_period,
            "volatility_lookback": volatility_lookback,
            "trend_threshold": float(trend_threshold),
            "volatility_multiplier": float(volatility_multiplier),
            "volatility_baseline": "prior_atr_ratio_median_only",
        },
    }


def summarize_trades_by_regime(
    backtest_result,
    regime_result,
    *,
    index_field="entry_index",
):
    """按指定的已收盘归因K线汇总交易；pipeline使用信号生成K线避免开仓K线收盘数据泄漏。"""
    if not isinstance(backtest_result, dict):
        raise ValueError("回测结果必须是字典")
    if not isinstance(regime_result, dict) or not isinstance(
        regime_result.get("regimes"), list
    ):
        raise ValueError("市场环境识别结果无效")
    trades = backtest_result.get("trades")
    regimes = regime_result["regimes"]
    if not isinstance(trades, list):
        raise ValueError("交易记录必须是列表")
    if not isinstance(index_field, str) or index_field not in {"entry_index", "regime_index"}:
        raise ValueError("index_field必须是entry_index或regime_index")

    grouped = {}
    for index, trade in enumerate(trades):
        if not isinstance(trade, dict):
            raise ValueError(f"第{index + 1}笔交易格式无效")
        regime_index = trade.get(index_field)
        if (
            isinstance(regime_index, bool)
            or not isinstance(regime_index, int)
            or regime_index < 0
            or regime_index >= len(regimes)
        ):
            raise ValueError(
                f"第{index + 1}笔交易缺少有效{index_field}"
            )
        net_pnl = trade.get("net_pnl")
        fees = trade.get("fees")
        if not _valid_number(net_pnl) or not _valid_number(fees) or fees < 0:
            raise ValueError(f"第{index + 1}笔交易盈亏或手续费无效")

        regime = regimes[regime_index].get("regime")
        if not isinstance(regime, str) or not regime:
            raise ValueError("市场环境标签无效")
        group = grouped.setdefault(regime, {
            "regime": regime,
            "trades": 0,
            "wins": 0,
            "losses": 0,
            "breakeven": 0,
            "gross_profit": 0.0,
            "gross_loss": 0.0,
            "net_profit": 0.0,
            "fees": 0.0,
        })
        pnl = float(net_pnl)
        group["trades"] += 1
        group["net_profit"] += pnl
        group["fees"] += float(fees)
        if pnl > 0:
            group["wins"] += 1
            group["gross_profit"] += pnl
        elif pnl < 0:
            group["losses"] += 1
            group["gross_loss"] += abs(pnl)
        else:
            group["breakeven"] += 1

    summaries = []
    for group in grouped.values():
        for field in ("net_profit", "fees", "gross_profit", "gross_loss"):
            if not math.isfinite(group[field]):
                raise ValueError("市场环境盈亏汇总溢出")
        trades_count = group["trades"]
        loss = group["gross_loss"]
        profit_factor = (
            group["gross_profit"] / loss
            if loss > 0
            else "infinity" if group["gross_profit"] > 0 else 0
        )
        summaries.append({
            **group,
            "win_rate_pct": round(group["wins"] / trades_count * 100, 4),
            "profit_factor": round(profit_factor, 6)
            if isinstance(profit_factor, (int, float)) else profit_factor,
            "net_profit": round(group["net_profit"], 8),
            "fees": round(group["fees"], 8),
        })

    return {
        "status": "success",
        "trade_count": len(trades),
        "groups": summaries,
        "attribution": (
            "signal_candle_regime"
            if index_field == "regime_index"
            else "entry_candle_regime"
        ),
        "automatic_strategy_selection": False,
    }
