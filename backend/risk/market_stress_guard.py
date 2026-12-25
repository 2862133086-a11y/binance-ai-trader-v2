"""Pre-entry market stress guard using only completed OHLC candles.

This guard blocks new paper entries during extreme range, gap or clustered
return conditions. It does not close existing positions.
"""
import math
import time

from backend.market_data.data_validator import validate_kline


class MarketStressGuard:
    def __init__(self, *, lookback=5, max_candle_range_pct=0.12,
                 max_rolling_abs_return_pct=0.20, max_gap_pct=0.05,
                 max_altcoin_candle_range_pct=0.08,
                 max_altcoin_rolling_abs_return_pct=0.12,
                 max_altcoin_gap_pct=0.03):
        if isinstance(lookback, bool) or not isinstance(lookback, int) or not 2 <= lookback <= 50:
            raise ValueError("lookback必须在2到50之间")
        self.lookback = lookback
        for name, value in (
            ("max_candle_range_pct", max_candle_range_pct),
            ("max_rolling_abs_return_pct", max_rolling_abs_return_pct),
            ("max_gap_pct", max_gap_pct),
            ("max_altcoin_candle_range_pct", max_altcoin_candle_range_pct),
            ("max_altcoin_rolling_abs_return_pct", max_altcoin_rolling_abs_return_pct),
            ("max_altcoin_gap_pct", max_altcoin_gap_pct),
        ):
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(float(value)) or not 0 < value <= 1):
                raise ValueError(f"{name}必须是0到1之间的有限比例")
            setattr(self, name, float(value))
        if (self.max_altcoin_candle_range_pct > self.max_candle_range_pct
                or self.max_altcoin_rolling_abs_return_pct > self.max_rolling_abs_return_pct
                or self.max_altcoin_gap_pct > self.max_gap_pct):
            raise ValueError("山寨币市场压力阈值不能宽于普通币")

    def evaluate(self, klines, *, is_altcoin=False, now_ms=None):
        if not isinstance(is_altcoin, bool):
            return {"status": "error", "allowed": False, "reason": "is_altcoin必须是布尔值"}
        if not isinstance(klines, list) or len(klines) < self.lookback + 1:
            return {"status": "insufficient_data", "allowed": False,
                    "reason": "市场压力检测历史K线不足", "breaches": ["insufficient_history"]}
        current_time = int(time.time() * 1000) if now_ms is None else now_ms
        if isinstance(current_time, bool) or not isinstance(current_time, int) or current_time < 0:
            return {"status": "error", "allowed": False,
                    "reason": "now_ms必须是非负毫秒整数", "breaches": ["invalid_clock"]}
        previous_open_time = None
        for index, candle in enumerate(klines):
            if not validate_kline(candle):
                return {"status": "error", "allowed": False,
                        "reason": f"第{index + 1}根K线无效", "breaches": ["invalid_kline"]}
            open_time = candle.get("open_time")
            close_time = candle.get("close_time")
            if (isinstance(open_time, bool) or not isinstance(open_time, int)
                    or isinstance(close_time, bool) or not isinstance(close_time, int)
                    or (previous_open_time is not None and open_time <= previous_open_time)):
                return {"status": "error", "allowed": False,
                        "reason": "K线时间必须严格递增", "breaches": ["invalid_kline_order"]}
            if close_time >= current_time:
                return {"status": "error", "allowed": False,
                        "reason": "市场压力守卫只接受已收盘K线", "breaches": ["unclosed_candle"]}
            previous_open_time = open_time
        recent = klines[-self.lookback - 1:]
        range_limit = (self.max_altcoin_candle_range_pct if is_altcoin
                       else self.max_candle_range_pct)
        return_limit = (self.max_altcoin_rolling_abs_return_pct if is_altcoin
                        else self.max_rolling_abs_return_pct)
        gap_limit = self.max_altcoin_gap_pct if is_altcoin else self.max_gap_pct
        range_ratios = []
        absolute_returns = []
        gap_ratios = []
        for previous, current in zip(recent, recent[1:]):
            previous_close = float(previous["close"])
            current_open = float(current["open"])
            current_high = float(current["high"])
            current_low = float(current["low"])
            current_close = float(current["close"])
            range_ratios.append((current_high - current_low) / previous_close)
            absolute_returns.append(abs(current_close - previous_close) / previous_close)
            gap_ratios.append(abs(current_open - previous_close) / previous_close)
        if not all(math.isfinite(value) for value in range_ratios + absolute_returns + gap_ratios):
            return {"status": "error", "allowed": False,
                    "reason": "市场压力指标计算溢出", "breaches": ["invalid_metric"]}
        maximum_range = max(range_ratios)
        try:
            rolling_abs_return = math.fsum(absolute_returns)
        except OverflowError:
            return {"status": "error", "allowed": False,
                    "reason": "连续收益累计计算溢出", "breaches": ["invalid_metric"]}
        maximum_gap = max(gap_ratios)
        breaches = []
        if maximum_range > range_limit:
            breaches.append("extreme_candle_range")
        if rolling_abs_return > return_limit:
            breaches.append("clustered_price_move")
        if maximum_gap > gap_limit:
            breaches.append("extreme_candle_gap")
        return {
            "status": "success", "allowed": not breaches,
            "breaches": breaches, "lookback_candles": self.lookback,
            "maximum_true_range_pct": maximum_range * 100,
            "rolling_absolute_return_pct": rolling_abs_return * 100,
            "maximum_gap_pct": maximum_gap * 100,
            "thresholds": {
                "candle_range_pct": range_limit * 100,
                "rolling_abs_return_pct": return_limit * 100,
                "gap_pct": gap_limit * 100,
            },
            "lookahead_safe": True, "existing_position_action": "none",
            "warning": ("仅阻止新的模拟开仓，不会自动平掉已有持仓；阈值是保守初始值，尚未按币种/周期校准。"
                "极端跳空、断网和盘口消失仍可能使任何退出估算失效。"),
        }
