"""策略分析与模拟交易编排模块。

串联行情完整性、趋势、ATR、市场结构、流动性、成交量、
综合决策、动态止损、做空专项审核、统一仓位和模拟交易。
本模块只调用 PaperTrader，不提供真实下单能力。
"""

import hashlib
import hmac
import json
import math
import secrets
import threading
import time
from collections import OrderedDict

from backend.market_data.data_validator import (
    validate_market_data,
    validate_timestamp,
)
from backend.market_data.kline_integrity_checker import (
    INTERVAL_MS,
    KlineIntegrityChecker,
)
from backend.risk.dynamic_stop_loss import calculate_dynamic_stop
from backend.risk.market_event_filter import MarketEventRiskFilter
from backend.backtest.market_regime import classify_market_regimes
from backend.risk.position_sizer import calculate_position_size
from backend.risk.portfolio_risk import PortfolioRiskManager
from backend.risk.short_guard import check_short_permission
from backend.strategy.order_book_analyzer import analyze_order_book
from backend.strategy.atr_analyzer import analyze_atr
from backend.strategy.decision_engine import make_decision
from backend.strategy.liquidity_analyzer import analyze_liquidity
from backend.strategy.liquidity_sweep import analyze_liquidity_sweep
from backend.strategy.market_structure import analyze_market_structure
from backend.strategy.multi_timeframe import analyze_multi_timeframe
from backend.strategy.trend_analyzer import analyze_trend
from backend.strategy.volume_analyzer import analyze_volume
from backend.trading.paper_trader import PaperTrader


def _valid_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False

    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _timestamp_ms(value):
    if isinstance(value, bool):
        return None

    try:
        timestamp = float(value)
    except (TypeError, ValueError, OverflowError):
        return None

    if not math.isfinite(timestamp) or timestamp < 0:
        return None

    if timestamp <= 100_000_000_000:
        timestamp *= 1000

    return timestamp if math.isfinite(timestamp) else None


def _hold(symbol, reason, details=None):
    result = {
        "status": "hold",
        "symbol": symbol,
        "decision": "HOLD",
        "reasons": [reason],
    }

    if details is not None:
        result["details"] = details

    return result


class TradingEngine:
    """将分析模块与模拟交易账户安全连接。"""

    def __init__(
        self,
        paper_trader=None,
        trend_short_period=20,
        trend_long_period=50,
        atr_period=14,
        volume_period=20,
        atr_multiplier=1.5,
        max_market_data_delay=30,
        max_entry_deviation_atr=0.5,
        min_risk_reward_ratio=1.5,
        min_altcoin_risk_reward_ratio=2.0,
        market_event_filter=None,
    ):
        if paper_trader is None:
            paper_trader = PaperTrader()

        if not isinstance(paper_trader, PaperTrader):
            raise ValueError("paper_trader 必须是 PaperTrader 实例")

        periods = (
            (trend_short_period, trend_long_period),
            (atr_period,),
            (volume_period,),
        )

        for group in periods:
            for period in group:
                if (
                    isinstance(period, bool)
                    or not isinstance(period, int)
                    or period <= 0
                ):
                    raise ValueError("分析周期必须是正整数")

        if trend_long_period <= trend_short_period:
            raise ValueError("长期趋势周期必须大于短期趋势周期")

        if not _valid_number(atr_multiplier) or atr_multiplier <= 0:
            raise ValueError("ATR缓冲系数必须是有限正数")

        if (
            not _valid_number(max_market_data_delay)
            or max_market_data_delay < 0
        ):
            raise ValueError("行情最大延迟必须是有限非负数")

        if (
            not _valid_number(max_entry_deviation_atr)
            or max_entry_deviation_atr <= 0
        ):
            raise ValueError("最大入场偏离ATR倍数必须是有限正数")

        if (
            not _valid_number(min_risk_reward_ratio)
            or min_risk_reward_ratio <= 0
            or not _valid_number(min_altcoin_risk_reward_ratio)
            or min_altcoin_risk_reward_ratio <= 0
            or min_altcoin_risk_reward_ratio < min_risk_reward_ratio
        ):
            raise ValueError("风险收益比阈值无效，山寨币阈值不得低于普通币")

        self.paper_trader = paper_trader
        self.portfolio_risk_manager = PortfolioRiskManager()
        self.trend_short_period = trend_short_period
        self.trend_long_period = trend_long_period
        self.atr_period = atr_period
        self.volume_period = volume_period
        self.atr_multiplier = float(atr_multiplier)
        self.max_market_data_delay = float(max_market_data_delay)
        self.max_entry_deviation_atr = float(
            max_entry_deviation_atr
        )
        self.min_risk_reward_ratio = float(min_risk_reward_ratio)
        self.min_altcoin_risk_reward_ratio = float(
            min_altcoin_risk_reward_ratio
        )
        if (
            market_event_filter is not None
            and not isinstance(market_event_filter, MarketEventRiskFilter)
        ):
            raise ValueError("market_event_filter 必须是 MarketEventRiskFilter 实例")
        self.market_event_filter = market_event_filter
        self._analysis_secret = secrets.token_bytes(32)
        self._analysis_use_lock = threading.Lock()
        self._consumed_analysis_signatures = OrderedDict()

    def apply_strategy_parameters(self, parameters):
        """应用注册表中经人工批准的信号参数；不允许修改风控/账户边界。"""
        allowed = {
            "trend_short_period", "trend_long_period", "atr_period",
            "volume_period", "atr_multiplier",
            "min_risk_reward_ratio", "min_altcoin_risk_reward_ratio",
        }
        if not isinstance(parameters, dict):
            raise ValueError("策略参数必须是字典")
        unknown = set(parameters) - allowed
        if unknown:
            raise ValueError(
                "策略参数包含禁止修改的字段：" + ",".join(sorted(unknown))
            )
        current = {
            name: getattr(self, name)
            for name in allowed
        }
        merged = {**current, **parameters}
        validated = TradingEngine(
            paper_trader=self.paper_trader,
            **merged,
            max_market_data_delay=self.max_market_data_delay,
            max_entry_deviation_atr=self.max_entry_deviation_atr,
        )
        for name in allowed:
            setattr(self, name, getattr(validated, name))
        return {
            "status": "applied",
            "parameters": {
                name: getattr(self, name)
                for name in sorted(allowed)
            },
            "risk_controls_mutable": False,
        }

    def _analysis_signature(self, analysis):
        """对本引擎生成的分析结果签名，防止执行前被调用方篡改。"""
        if not isinstance(analysis, dict):
            return None

        payload = {
            key: value
            for key, value in analysis.items()
            if key != "_execution_signature"
        }
        try:
            encoded = json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError, OverflowError):
            return None

        return hmac.new(
            self._analysis_secret,
            encoded,
            hashlib.sha256,
        ).hexdigest()

    def _seal_analysis(self, analysis):
        """为当前引擎生成的分析结果附加内部执行签名。"""
        if isinstance(analysis, dict):
            analysis.setdefault("analysis_timestamp", time.time())
        signature = self._analysis_signature(analysis)
        if signature is None:
            raise ValueError("分析结果无法签名")
        analysis["_execution_signature"] = signature
        return analysis

    def _verify_analysis(self, analysis):
        if not isinstance(analysis, dict):
            return False

        provided = analysis.get("_execution_signature")
        if not isinstance(provided, str):
            return False

        expected = self._analysis_signature(analysis)
        if expected is None:
            return False

        return hmac.compare_digest(provided, expected)

    def _consume_analysis_signature(self, analysis):
        """同一份已签名分析只能尝试执行一次，防止重复信号重放。"""
        signature = analysis.get("_execution_signature")
        with self._analysis_use_lock:
            if signature in self._consumed_analysis_signatures:
                return False

            self._consumed_analysis_signatures[signature] = None
            if len(self._consumed_analysis_signatures) > 10_000:
                self._consumed_analysis_signatures.popitem(last=False)

        return True

    def analyze(
        self,
        symbol,
        klines,
        interval="5m",
        is_altcoin=False,
        current_time=None,
        timeframe_klines=None,
    ):
        """分析一批已收盘K线，生成带动态止损的交易建议。

        本方法不执行开仓。返回 LONG/SHORT 后仍需调用 execute，
        并提供最新且通过时效检查的行情价格。
        """

        if not isinstance(symbol, str) or not symbol.strip():
            return _hold("", "交易对名称无效")

        symbol = symbol.strip().upper()

        if not symbol.isalnum() or len(symbol) > 30:
            return _hold(symbol, "交易对名称格式无效")

        if not isinstance(is_altcoin, bool):
            return _hold(symbol, "山寨币标记无效")

        if not isinstance(klines, list):
            return _hold(symbol, "K线数据必须是列表")

        # current_time仅用于受控测试/调用方时钟注入，绝不允许
        # 通过传入未来时间把尚未收盘的K线伪装成已收盘数据。
        if current_time is not None:
            if (
                isinstance(current_time, bool)
                or not isinstance(current_time, int)
                or current_time < 0
            ):
                return _hold(symbol, "分析时间必须是非负毫秒整数")
            if current_time > int(time.time() * 1000):
                return _hold(symbol, "分析时间不能位于当前真实时间之后")

        try:
            integrity = KlineIntegrityChecker(interval).check(
                klines,
                current_time=current_time,
            )
        except (TypeError, ValueError, OverflowError) as error:
            return _hold(
                symbol,
                f"K线完整性检查失败：{error}",
            )

        if not integrity["valid"]:
            return _hold(
                symbol,
                "K线数据不完整或包含未收盘数据",
                integrity.get("errors", []),
            )

        if interval == "3d":
            interval_ms = 259_200_000
        elif interval == "1w":
            interval_ms = 604_800_000
        else:
            interval_ms = INTERVAL_MS.get(interval)

        if interval_ms is None:
            return _hold(symbol, "当前分析周期不受支持")

        now_ms = (
            int(time.time() * 1000)
            if current_time is None
            else current_time
        )
        latest_close_time = klines[-1].get("close_time")

        if (
            isinstance(latest_close_time, bool)
            or not isinstance(latest_close_time, int)
            or latest_close_time < 0
            or now_ms - latest_close_time
            > interval_ms + self.max_market_data_delay * 1000
        ):
            return _hold(symbol, "最新K线已过期，禁止使用陈旧行情分析")

        if self.market_event_filter is not None:
            event_check = self.market_event_filter.check_entry(
                symbol,
                now_ms=now_ms,
            )
            if not event_check.get("allowed"):
                return _hold(
                    symbol,
                    event_check.get(
                        "reason", "市场事件风险过滤未通过，禁止开仓",
                    ),
                    event_check,
                )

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
        except (ArithmeticError, KeyError, TypeError, ValueError) as error:
            return _hold(
                symbol,
                f"市场分析失败，停止交易：{error}",
            )

        if atr.get("status") != "success":
            return _hold(symbol, "ATR数据不足，停止交易")

        market_regime_evidence = None
        market_regime = None
        market_regime_version = None
        try:
            regime_result = classify_market_regimes(klines)
            candidate = regime_result["regimes"][-1]
            candidate_label = candidate.get("regime") if isinstance(candidate, dict) else None
            if (
                regime_result.get("status") == "success"
                and isinstance(candidate_label, str)
                and candidate_label
                and candidate_label not in {"warmup", "unavailable"}
            ):
                market_regime_evidence = candidate
                market_regime = candidate_label
                # Bump this identifier whenever classifier logic or default
                # parameters change; it is persisted with decision-time evidence.
                market_regime_version = "market_regime_v1"
            else:
                market_regime_evidence = candidate if isinstance(candidate, dict) else None
        except (ArithmeticError, KeyError, TypeError, ValueError):
            market_regime_evidence = None

        try:
            liquidity_sweep = analyze_liquidity_sweep(klines)
        except (ArithmeticError, KeyError, TypeError, ValueError):
            liquidity_sweep = {
                "status": "unavailable",
                "signal": "none",
                "reason": "流动性扫单研究数据不足或无效",
                "lookahead_safe": True,
                "executable_signal": False,
            }

        multi_timeframe = None
        if timeframe_klines is not None:
            multi_timeframe = analyze_multi_timeframe(
                base_interval=interval,
                base_klines=klines,
                timeframe_klines=timeframe_klines,
                current_time=now_ms,
            )
            if multi_timeframe.get("status") != "success":
                return _hold(
                    symbol,
                    multi_timeframe.get(
                        "reason", "多时间周期确认未通过，停止交易",
                    ),
                    multi_timeframe,
                )
            if multi_timeframe.get("direction") != trend.get("direction"):
                return _hold(symbol, "多时间周期方向与基础策略趋势不一致")

        decision = make_decision(
            trend,
            atr,
            structure,
            liquidity,
            volume,
        )

        if decision.get("decision") == "HOLD":
            return {
                "status": "hold",
                "symbol": symbol,
                **decision,
                "market_regime": market_regime,
                "market_regime_version": market_regime_version,
                "market_regime_evidence": market_regime_evidence,
                "liquidity_sweep": liquidity_sweep,
            }

        side = decision["decision"].lower()
        current_price = liquidity["latest_close"]
        take_profit = decision.get("liquidity_target")

        if (
            not _valid_number(take_profit)
            or take_profit <= 0
            or (
                side == "long"
                and take_profit <= current_price
            )
            or (
                side == "short"
                and take_profit >= current_price
            )
        ):
            return _hold(symbol, "缺少有效且方向正确的止盈目标")

        if side == "long":
            structure_price = liquidity.get("nearest_sell_side")
        else:
            structure_price = liquidity.get("nearest_buy_side")

        if not _valid_number(structure_price):
            return _hold(symbol, "缺少有效市场结构止损参考价")

        try:
            stop = calculate_dynamic_stop(
                direction=side,
                entry_price=current_price,
                atr=atr["atr"],
                structure_price=structure_price,
                atr_multiplier=self.atr_multiplier,
            )
        except (ArithmeticError, TypeError, ValueError) as error:
            return _hold(
                symbol,
                f"动态止损计算失败，停止交易：{error}",
            )

        risk_distance = stop["risk_distance"]
        reward_distance = abs(take_profit - current_price)

        if (
            not _valid_number(risk_distance)
            or risk_distance <= 0
            or not _valid_number(reward_distance)
            or reward_distance <= 0
        ):
            return _hold(symbol, "风险或潜在收益距离无效")

        risk_reward_ratio = reward_distance / risk_distance

        if not _valid_number(risk_reward_ratio):
            return _hold(symbol, "风险收益比计算无效")

        short_approved = False
        short_audit = None
        nearest_support = liquidity.get("nearest_sell_side")
        has_nearby_support = (
            nearest_support is not None
            and current_price - nearest_support
            <= atr["atr"] * self.atr_multiplier
        )

        if side == "short":
            short_audit = check_short_permission(
                trend_direction=trend.get("direction"),
                structure_direction=structure.get("direction"),
                volume_status=volume.get("status"),
                atr_ratio=atr.get("atr_ratio"),
                is_altcoin=is_altcoin,
                has_nearby_support=has_nearby_support,
            )

            if not short_audit["approved"]:
                return _hold(
                    symbol,
                    "做空专项审核未通过",
                    short_audit["reason"],
                )

            short_approved = True

        minimum_ratio = (
            self.min_altcoin_risk_reward_ratio
            if is_altcoin
            else self.min_risk_reward_ratio
        )

        if risk_reward_ratio < minimum_ratio:
            return _hold(
                symbol,
                f"风险收益比{risk_reward_ratio:.3f}低于最低要求{minimum_ratio:.3f}",
            )

        result = {
            "status": "success",
            "symbol": symbol,
            "decision": decision["decision"],
            "reasons": decision["reasons"],
            "current_price": current_price,
            "atr": atr["atr"],
            "atr_ratio": atr["atr_ratio"],
            "trend_direction": trend.get("direction"),
            "structure_direction": structure.get("direction"),
            "volume_status": volume.get("status"),
            "has_nearby_support": has_nearby_support,
            "nearest_support": nearest_support,
            "liquidity_target": decision.get("liquidity_target"),
            "stop_loss": stop["stop_loss"],
            "take_profit": take_profit,
            "risk_distance": risk_distance,
            "reward_distance": reward_distance,
            "risk_reward_ratio": round(risk_reward_ratio, 6),
            "atr_multiplier": self.atr_multiplier,
            "is_altcoin": is_altcoin,
            "short_approved": short_approved,
            "short_audit": short_audit,
            "market_regime": market_regime,
            "market_regime_version": market_regime_version,
            "market_regime_evidence": market_regime_evidence,
            "liquidity_sweep": liquidity_sweep,
        }
        if multi_timeframe is not None:
            result["multi_timeframe"] = multi_timeframe
        return self._seal_analysis(result)

    def execute(
        self,
        analysis,
        entry_price,
        entry_timestamp,
        entry_symbol,
        order_book,
        order_registered_callback=None,
    ):
        """将已批准的分析建议送入模拟交易账户。

        必须使用本引擎 analyze() 返回且未经修改的签名分析结果，
        并提供最新行情价格和时间戳。真实交易接口不存在，
        本方法只会调用 PaperTrader。
        """

        if not isinstance(analysis, dict):
            return {
                "status": "rejected",
                "reason": "分析结果格式无效",
            }

        if not self._verify_analysis(analysis):
            return {
                "status": "rejected",
                "reason": "分析结果未由当前交易引擎签发或内容已被修改",
            }

        if not self._consume_analysis_signature(analysis):
            return {
                "status": "rejected",
                "reason": "这份策略分析已经尝试执行过，必须重新分析",
            }

        if self.paper_trader.position is not None:
            return {
                "status": "rejected",
                "reason": "当前模拟账户已有持仓，单仓位规则禁止再次开仓",
            }

        if analysis.get("status") != "success":
            return {
                "status": "rejected",
                "reason": "分析结果未通过，禁止执行",
            }

        if not validate_timestamp(
            analysis.get("analysis_timestamp"),
            max_delay=self.max_market_data_delay,
        ):
            return {
                "status": "rejected",
                "reason": "策略分析结果已过期，必须重新分析",
            }

        decision = analysis.get("decision")

        if decision not in ("LONG", "SHORT"):
            return {
                "status": "rejected",
                "reason": "当前没有有效开仓信号",
            }

        symbol = analysis.get("symbol")
        is_altcoin = analysis.get("is_altcoin")
        short_approved = analysis.get("short_approved")

        if (
            not isinstance(symbol, str)
            or not symbol
            or not isinstance(is_altcoin, bool)
            or not isinstance(short_approved, bool)
        ):
            return {
                "status": "rejected",
                "reason": "分析结果缺少有效交易参数",
            }

        if (
            not isinstance(entry_symbol, str)
            or entry_symbol.strip().upper() != symbol
        ):
            return {
                "status": "rejected",
                "reason": "最新行情交易对与分析交易对不一致",
            }

        if self.market_event_filter is not None:
            event_check = self.market_event_filter.check_entry(symbol)
            if not event_check.get("allowed"):
                return {
                    "status": "rejected",
                    "reason": event_check.get(
                        "reason", "市场事件风险过滤未通过，禁止开仓",
                    ),
                    "market_event_risk": event_check,
                }

        if decision == "SHORT":
            short_audit = analysis.get("short_audit")
            if (
                short_approved is not True
                or not isinstance(short_audit, dict)
                or short_audit.get("approved") is not True
            ):
                return {
                    "status": "rejected",
                    "reason": "做空尚未通过专项审核",
                }

            # 不仅信任分析阶段的布尔标记；执行阶段根据分析证据重新审核，
            # 防止调用方只伪造 short_approved=True 就绕过做空限制。
            short_current_price = analysis.get("current_price")
            short_atr = analysis.get("atr")
            if (
                not _valid_number(short_current_price)
                or short_current_price <= 0
                or not _valid_number(short_atr)
                or short_atr <= 0
            ):
                return {
                    "status": "rejected",
                    "reason": "执行阶段做空价格或ATR证据无效",
                }

            nearest_support = analysis.get("nearest_support")
            if nearest_support is None:
                has_nearby_support = False
            elif (
                not _valid_number(nearest_support)
                or nearest_support <= 0
            ):
                return {
                    "status": "rejected",
                    "reason": "执行阶段做空支撑位证据无效",
                }
            else:
                has_nearby_support = (
                    short_current_price - nearest_support
                    <= short_atr * self.atr_multiplier
                )

            execution_short_audit = check_short_permission(
                trend_direction=analysis.get("trend_direction"),
                structure_direction=analysis.get("structure_direction"),
                volume_status=analysis.get("volume_status"),
                atr_ratio=short_atr / short_current_price,
                is_altcoin=is_altcoin,
                has_nearby_support=has_nearby_support,
            )
            if not execution_short_audit["approved"]:
                return {
                    "status": "rejected",
                    "reason": "执行阶段做空专项复核未通过",
                    "short_audit": execution_short_audit,
                }

            if not self.paper_trader.allow_short:
                return {
                    "status": "rejected",
                    "reason": (
                        "当前模拟账户默认关闭做空；完整保证金与强平模型完成前不允许启用"
                    ),
                }

        if not validate_market_data(
            {
                "price": entry_price,
                "timestamp": entry_timestamp,
            },
            max_delay=self.max_market_data_delay,
        ):
            return {
                "status": "rejected",
                "reason": "最新行情无效、过期或时间戳位于未来",
            }

        if (
            not isinstance(order_book, dict)
            or order_book.get("status") != "success"
            or order_book.get("symbol") != symbol
            or not validate_timestamp(
                order_book.get("timestamp"),
                max_delay=self.max_market_data_delay,
            )
        ):
            return {
                "status": "rejected",
                "reason": "订单簿缺失、币种不匹配或行情已过期",
            }

        last_update_id = order_book.get("last_update_id")
        if (
            isinstance(last_update_id, bool)
            or not isinstance(last_update_id, int)
            or last_update_id < 0
        ):
            return {
                "status": "rejected",
                "reason": "订单簿更新编号无效",
            }

        quote_timestamp_ms = _timestamp_ms(entry_timestamp)
        order_book_timestamp_ms = _timestamp_ms(
            order_book.get("timestamp")
        )
        max_quote_book_skew_ms = (
            min(self.max_market_data_delay, 2.0) * 1000
        )
        if (
            quote_timestamp_ms is None
            or order_book_timestamp_ms is None
            or quote_timestamp_ms - order_book_timestamp_ms
            > max_quote_book_skew_ms
        ):
            return {
                "status": "rejected",
                "reason": "订单簿快照相对最新报价过旧，拒绝使用旧盘口",
            }

        current_price = analysis.get("current_price")
        atr = analysis.get("atr")
        stop_loss = analysis.get("stop_loss")
        take_profit = analysis.get("take_profit")

        if not all(
            _valid_number(value) and value > 0
            for value in (
                current_price,
                atr,
                stop_loss,
                take_profit,
            )
        ):
            return {
                "status": "rejected",
                "reason": "分析结果中的价格或ATR无效",
            }

        entry_price = float(entry_price)
        deviation = abs(entry_price - current_price) / float(atr)

        if (
            not math.isfinite(deviation)
            or deviation > self.max_entry_deviation_atr
        ):
            return {
                "status": "rejected",
                "reason": "最新价格偏离分析价格过大，必须重新分析",
            }

        side = decision.lower()

        try:
            # 先按当前报价估算仓位，再根据订单簿吃单均价迭代校准；
            # 最终仓位和模拟成交价使用同一参考价，避免低估成交风险。
            reference_entry_price = entry_price
            sized = None
            order_book_audit = None
            converged = False

            for _ in range(5):
                sized = calculate_position_size(
                    account_balance=self.paper_trader.balance,
                    entry_price=reference_entry_price,
                    stop_loss=stop_loss,
                    is_altcoin=is_altcoin,
                    direction=side,
                    fee_rate=self.paper_trader.fee_rate,
                    slippage_rate=self.paper_trader.slippage_rate,
                )

                if sized["quantity"] <= 0:
                    return {
                        "status": "rejected",
                        "reason": "风险限制下无法计算出有效仓位",
                    }

                order_book_audit = analyze_order_book(
                    order_book,
                    side=side,
                    quantity=sized["quantity"],
                    is_altcoin=is_altcoin,
                )

                if not order_book_audit["allowed"]:
                    return {
                        "status": "rejected",
                        "reason": "订单簿风险审核未通过",
                        "order_book_audit": order_book_audit,
                    }

                quote_deviation = (
                    abs(entry_price - order_book_audit["mid_price"])
                    / order_book_audit["mid_price"]
                )
                max_quote_deviation = (
                    0.003 if is_altcoin else 0.005
                )

                if quote_deviation > max_quote_deviation:
                    return {
                        "status": "rejected",
                        "reason": "最新报价与订单簿中间价偏离过大",
                        "order_book_audit": order_book_audit,
                    }

                next_reference_price = (
                    order_book_audit["estimated_fill_price"]
                )

                if math.isclose(
                    next_reference_price,
                    reference_entry_price,
                    rel_tol=1e-9,
                    abs_tol=1e-8,
                ):
                    reference_entry_price = next_reference_price
                    sized = calculate_position_size(
                        account_balance=self.paper_trader.balance,
                        entry_price=reference_entry_price,
                        stop_loss=stop_loss,
                        is_altcoin=is_altcoin,
                        direction=side,
                        fee_rate=self.paper_trader.fee_rate,
                        slippage_rate=self.paper_trader.slippage_rate,
                    )

                    order_book_audit = analyze_order_book(
                        order_book,
                        side=side,
                        quantity=sized["quantity"],
                        is_altcoin=is_altcoin,
                    )

                    if (
                        sized["quantity"] > 0
                        and order_book_audit["allowed"]
                        and math.isclose(
                            order_book_audit["estimated_fill_price"],
                            reference_entry_price,
                            rel_tol=1e-9,
                            abs_tol=1e-8,
                        )
                    ):
                        converged = True
                        break

                    if not order_book_audit["allowed"]:
                        return {
                            "status": "rejected",
                            "reason": "最终仓位订单簿审核未通过",
                            "order_book_audit": order_book_audit,
                        }

                    reference_entry_price = (
                        order_book_audit["estimated_fill_price"]
                    )
                else:
                    reference_entry_price = next_reference_price

            if not converged:
                return {
                    "status": "rejected",
                    "reason": "订单簿成交价格与仓位计算未能收敛",
                    "order_book_audit": order_book_audit,
                }

            # PaperTrader还会对订单簿参考成交价施加模拟开仓滑点；
            # 最低RR必须按最终模拟成交价核验，不能只按参考价核验。
            if side == "long":
                actual_entry_price = reference_entry_price * (
                    1 + self.paper_trader.slippage_rate
                )
                execution_risk_distance = (
                    actual_entry_price - stop_loss
                )
                execution_reward_distance = (
                    take_profit - actual_entry_price
                )
            else:
                actual_entry_price = reference_entry_price * (
                    1 - self.paper_trader.slippage_rate
                )
                execution_risk_distance = (
                    stop_loss - actual_entry_price
                )
                execution_reward_distance = (
                    actual_entry_price - take_profit
                )

            if (
                execution_risk_distance <= 0
                or execution_reward_distance <= 0
            ):
                return {
                    "status": "rejected",
                    "reason": "订单簿成交价格已破坏止损或止盈方向",
                }

            execution_risk_reward_ratio = (
                execution_reward_distance
                / execution_risk_distance
            )

            if not _valid_number(execution_risk_reward_ratio):
                return {
                    "status": "rejected",
                    "reason": "实际风险收益比计算无效",
                }

            minimum_ratio = (
                self.min_altcoin_risk_reward_ratio
                if is_altcoin
                else self.min_risk_reward_ratio
            )

            if execution_risk_reward_ratio < minimum_ratio:
                return {
                    "status": "rejected",
                    "reason": (
                        f"实际风险收益比{execution_risk_reward_ratio:.3f}"
                        f"低于最低要求{minimum_ratio:.3f}"
                    ),
                }

            portfolio_risk = self.portfolio_risk_manager.evaluate(
                [{
                    "symbol": symbol,
                    "side": side,
                    "quantity": sized["quantity"],
                    "entry_price": actual_entry_price,
                    "stop_loss": stop_loss,
                    "is_altcoin": is_altcoin,
                    "short_approved": short_approved,
                }],
                account_equity=self.paper_trader.balance,
            )
            if not portfolio_risk["allowed"]:
                return {
                    "status": "rejected",
                    "reason": "账户组合风险预算未通过",
                    "portfolio_risk": portfolio_risk,
                }

            paper_order = None
            if order_registered_callback is not None:
                if not callable(order_registered_callback):
                    raise ValueError("order_registered_callback 必须可调用")
                paper_order = order_registered_callback(
                    symbol=symbol,
                    side=side,
                    quantity=sized["quantity"],
                    entry_price=reference_entry_price,
                    decision_context={
                        # Public Binance ticker timestamps are milliseconds;
                        # normalize to seconds because the evidence schema stores
                        # decision timestamps in seconds regardless of input unit.
                        "decision_timestamp": (
                            float(_timestamp_ms(entry_timestamp)) / 1000
                            if _timestamp_ms(entry_timestamp) is not None
                            else None
                        ),
                        "decision_timestamp_unit": "s",
                        "arrival_mid_price": float(order_book_audit["mid_price"]),
                        "market_regime": analysis.get("market_regime"),
                        "market_regime_version": analysis.get("market_regime_version"),
                        "orderbook_snapshot_timestamp": (
                            int(_timestamp_ms(order_book.get("timestamp", order_book.get("E", order_book.get("T")))))
                            if _timestamp_ms(order_book.get("timestamp", order_book.get("E", order_book.get("T")))) is not None
                            else None
                        ),
                        "orderbook_snapshot_timestamp_unit": "ms",
                        "orderbook_snapshot_age_ms": (
                            max(
                                0,
                                int(_timestamp_ms(entry_timestamp))
                                - int(_timestamp_ms(order_book.get("timestamp", order_book.get("E", order_book.get("T"))))),
                            )
                            if _timestamp_ms(entry_timestamp) is not None
                            and _timestamp_ms(order_book.get("timestamp", order_book.get("E", order_book.get("T")))) is not None
                            else None
                        ),
                        "spread_bps": float(order_book_audit["spread_ratio"]) * 10000,
                        "bid_depth_usdt": float(order_book_audit["bid_depth_value"]),
                        "ask_depth_usdt": float(order_book_audit["ask_depth_value"]),
                        "decision_context_version": 1,
                    },
                )

            position = self.paper_trader.open_position(
                symbol=symbol,
                side=side,
                quantity=sized["quantity"],
                entry_price=reference_entry_price,
                stop_loss=stop_loss,
                is_altcoin=is_altcoin,
                short_approved=short_approved,
                take_profit=take_profit,
                paper_order_id=(
                    paper_order.get("order_id")
                    if isinstance(paper_order, dict) else None
                ),
                paper_order_version=(
                    paper_order.get("version")
                    if isinstance(paper_order, dict) else None
                ),
                paper_order_event_id=(
                    paper_order.get("fill_event_id")
                    if isinstance(paper_order, dict) else None
                ),
            )

        except (ArithmeticError, TypeError, ValueError) as error:
            return {
                "status": "rejected",
                "reason": str(error),
            }

        return {
            "status": "executed",
            "symbol": position.symbol,
            "side": position.side,
            "quantity": position.quantity,
            "entry_price": position.entry_price,
            "stop_loss": position.stop_loss,
            "take_profit": position.take_profit,
            "risk_reward_ratio": round(
                execution_risk_reward_ratio,
                6,
            ),
            "risk_amount": sized["risk_amount"],
            "position_value": sized["position_value"],
            "is_altcoin": position.is_altcoin,
            "order_book_audit": order_book_audit,
            "portfolio_risk": portfolio_risk,
        }

    def update_price(
        self,
        symbol,
        market_price,
        timestamp,
        order_registered_callback=None,
    ):
        """只接受新鲜行情，并将价格交给模拟账户监控止损/止盈。"""

        if not isinstance(symbol, str) or not symbol.strip():
            return {
                "status": "rejected",
                "reason": "交易对名称无效",
            }

        if not validate_market_data(
            {
                "price": market_price,
                "timestamp": timestamp,
            },
            max_delay=self.max_market_data_delay,
        ):
            return {
                "status": "rejected",
                "reason": "最新行情无效、过期或时间戳位于未来",
            }

        trade = self.paper_trader.update_price(
            symbol,
            market_price,
            order_registered_callback=order_registered_callback,
        )

        if trade is not None:
            return {
                "status": "closed",
                "trade": trade,
            }

        return {
            "status": "updated",
            "trade": None,
        }
