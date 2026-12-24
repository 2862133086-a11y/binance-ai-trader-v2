"""将统一规则策略接入历史回测的适配器。

策略只读取 BacktestEngine 提供的已收盘历史K线，
输出信号、动态止损和流动性止盈目标，不执行下单。
"""

import math

from backend.risk.dynamic_stop_loss import calculate_dynamic_stop
from backend.risk.short_guard import check_short_permission
from backend.strategy.atr_analyzer import analyze_atr
from backend.strategy.decision_engine import make_decision
from backend.strategy.liquidity_analyzer import analyze_liquidity
from backend.strategy.market_structure import analyze_market_structure
from backend.strategy.trend_analyzer import analyze_trend
from backend.strategy.volume_analyzer import analyze_volume


class RuleBasedBacktestStrategy:
    """复用生产策略分析逻辑进行历史回测。"""

    def __init__(
        self,
        is_altcoin=False,
        trend_short_period=20,
        trend_long_period=50,
        atr_period=14,
        volume_period=20,
        atr_multiplier=1.5,
        min_risk_reward_ratio=1.5,
        min_altcoin_risk_reward_ratio=2.0,
    ):
        if not isinstance(is_altcoin, bool):
            raise ValueError("is_altcoin必须是布尔值")

        for period in (
            trend_short_period,
            trend_long_period,
            atr_period,
            volume_period,
        ):
            if (
                isinstance(period, bool)
                or not isinstance(period, int)
                or period <= 0
            ):
                raise ValueError("分析周期必须是正整数")

        if trend_long_period <= trend_short_period:
            raise ValueError("长期趋势周期必须大于短期趋势周期")

        if (
            isinstance(atr_multiplier, bool)
            or not isinstance(atr_multiplier, (int, float))
            or not 0 < atr_multiplier <= 5
        ):
            raise ValueError("ATR缓冲系数必须大于0且不超过5")

        self.is_altcoin = is_altcoin
        self.trend_short_period = trend_short_period
        self.trend_long_period = trend_long_period
        self.atr_period = atr_period
        if (
            isinstance(min_risk_reward_ratio, bool)
            or not isinstance(min_risk_reward_ratio, (int, float))
            or not math.isfinite(min_risk_reward_ratio)
            or min_risk_reward_ratio <= 0
            or isinstance(min_altcoin_risk_reward_ratio, bool)
            or not isinstance(min_altcoin_risk_reward_ratio, (int, float))
            or not math.isfinite(min_altcoin_risk_reward_ratio)
            or min_altcoin_risk_reward_ratio <= 0
            or min_altcoin_risk_reward_ratio < min_risk_reward_ratio
        ):
            raise ValueError("风险收益比阈值无效")

        self.volume_period = volume_period
        self.atr_multiplier = float(atr_multiplier)
        self.min_risk_reward_ratio = float(min_risk_reward_ratio)
        self.min_altcoin_risk_reward_ratio = float(
            min_altcoin_risk_reward_ratio
        )

    def __call__(self, history):
        """接收 StrategyHistory，返回下一根K线开盘执行的信号。"""

        klines = getattr(history, "klines", None)

        if not isinstance(klines, list) or not klines:
            return "hold"

        if len(klines) < max(
            self.trend_long_period,
            self.atr_period + 1,
            self.volume_period + 1,
        ):
            return "hold"

        try:
            closes = [candle["close"] for candle in klines]

            trend = analyze_trend(
                closes,
                short_period=self.trend_short_period,
                long_period=self.trend_long_period,
            )
            atr = analyze_atr(
                klines,
                period=self.atr_period,
            )
            structure = analyze_market_structure(klines)
            liquidity = analyze_liquidity(
                klines,
                swing_highs=structure.get("swing_highs", []),
                swing_lows=structure.get("swing_lows", []),
            )
            volume = analyze_volume(
                klines,
                period=self.volume_period,
            )
        except (ArithmeticError, KeyError, TypeError, ValueError):
            return "hold"

        if atr.get("status") != "success":
            return "hold"

        decision = make_decision(
            trend,
            atr,
            structure,
            liquidity,
            volume,
        )

        if decision.get("decision") == "HOLD":
            return "hold"

        side = decision["decision"].lower()
        current_price = liquidity["latest_close"]

        if side == "long":
            structure_price = liquidity.get("nearest_sell_side")
        else:
            structure_price = liquidity.get("nearest_buy_side")

        if structure_price is None:
            return "hold"

        try:
            stop = calculate_dynamic_stop(
                direction=side,
                entry_price=current_price,
                atr=atr["atr"],
                structure_price=structure_price,
                atr_multiplier=self.atr_multiplier,
            )
        except (ArithmeticError, TypeError, ValueError):
            return "hold"

        take_profit = decision.get("liquidity_target")

        if side == "long":
            if take_profit is None or take_profit <= current_price:
                return "hold"
        else:
            if take_profit is None or take_profit >= current_price:
                return "hold"

        risk_reward_ratio = (
            abs(take_profit - current_price)
            / stop["risk_distance"]
        )
        minimum_ratio = (
            self.min_altcoin_risk_reward_ratio
            if self.is_altcoin
            else self.min_risk_reward_ratio
        )

        if risk_reward_ratio < minimum_ratio:
            return "hold"

        short_approved = False

        if side == "short":
            nearest_support = liquidity.get("nearest_sell_side")
            has_nearby_support = (
                nearest_support is not None
                and current_price - nearest_support
                <= atr["atr"] * self.atr_multiplier
            )

            short_audit = check_short_permission(
                trend_direction=trend.get("direction"),
                structure_direction=structure.get("direction"),
                volume_status=volume.get("status"),
                atr_ratio=atr.get("atr_ratio"),
                is_altcoin=self.is_altcoin,
                has_nearby_support=has_nearby_support,
            )

            if not short_audit["approved"]:
                return "hold"

            short_approved = True

        return {
            "signal": side,
            "stop_loss": stop["stop_loss"],
            "take_profit": take_profit,
            "is_altcoin": self.is_altcoin,
            "short_approved": short_approved,
            "risk_reward_ratio": risk_reward_ratio,
        }
