
"""历史行情回测引擎。

支持：
1. 单仓位管理
2. 下一根K线开盘成交
3. 根据止损距离计算仓位
4. 手续费和滑点纳入风险预算
5. 自动止损和跳空处理
6. 做空专项开关
7. 逐K线账户净值记录
8. 回测状态自动重置
9. 数值安全检查
10. 止损后观察一个完整K线
11. 保留交易记录的原始计算精度

注意：
这是简化的现货式盈亏回测模型，
不模拟永续合约保证金、强平和资金费率。
"""

import math
from copy import deepcopy

from backend.risk.position_sizer import calculate_position_size
from backend.risk.trade_guard import check_trade_permission


MAX_RISK_PERCENT = 0.005
MAX_POSITION_PERCENT = 0.20


def _valid_number(value):
    """检查是否为有限数字，拒绝 bool 和溢出数值。"""

    if isinstance(value, bool):
        return False

    if not isinstance(value, (int, float)):
        return False

    try:
        return math.isfinite(float(value))
    except (ValueError, TypeError, OverflowError):
        return False


class StrategyHistory(list):
    """兼容旧收盘价列表，同时提供截至当前K线的OHLCV数据。"""

    def __init__(self, closes, candles):
        super().__init__(closes)
        self.klines = deepcopy(candles)
        self.candles = self.klines


class BacktestEngine:

    def __init__(
        self,
        initial_balance=200.0,
        fee_rate=0.001,
        slippage_rate=0.0005,
        risk_percent=0.005,
        max_position_percent=0.20,
        stop_loss_percent=0.02,
        allow_short=False,
        min_risk_reward_ratio=1.5,
        min_altcoin_risk_reward_ratio=2.0,
    ):
        values = [
            initial_balance,
            fee_rate,
            slippage_rate,
            risk_percent,
            max_position_percent,
            stop_loss_percent,
        ]

        if not all(_valid_number(v) for v in values):
            raise ValueError("回测参数必须是有效数字")

        if initial_balance <= 0:
            raise ValueError("初始资金必须大于零")

        if not 0 <= fee_rate <= 0.01:
            raise ValueError("手续费率必须在0到1%之间")

        if not 0 <= slippage_rate <= 0.02:
            raise ValueError("滑点比例必须在0到2%之间")

        if not 0 < risk_percent <= MAX_RISK_PERCENT:
            raise ValueError("单笔风险不能超过账户资金的0.5%")

        if not 0 < max_position_percent <= MAX_POSITION_PERCENT:
            raise ValueError("最大仓位不能超过账户资金的20%")

        if not 0 < stop_loss_percent < 1:
            raise ValueError("止损比例必须大于0且小于100%")

        if not isinstance(allow_short, bool):
            raise ValueError("allow_short必须是布尔值")

        if (
            not _valid_number(min_risk_reward_ratio)
            or min_risk_reward_ratio <= 0
            or not _valid_number(min_altcoin_risk_reward_ratio)
            or min_altcoin_risk_reward_ratio <= 0
            or min_altcoin_risk_reward_ratio < min_risk_reward_ratio
        ):
            raise ValueError("风险收益比阈值无效，山寨币阈值不得低于普通币")

        self.initial_balance = float(initial_balance)
        self.fee_rate = float(fee_rate)
        self.slippage_rate = float(slippage_rate)
        self.risk_percent = float(risk_percent)
        self.max_position_percent = float(max_position_percent)
        self.stop_loss_percent = float(stop_loss_percent)
        self.allow_short = allow_short
        self.min_risk_reward_ratio = float(min_risk_reward_ratio)
        self.min_altcoin_risk_reward_ratio = float(
            min_altcoin_risk_reward_ratio
        )

        self._reset()

    def _reset(self):
        """重置回测状态。"""

        self.balance = self.initial_balance
        self.bankrupt = False
        self.trades = []
        self.equity_curve = [self.initial_balance]

    def _normalize_prices(self, prices):
        """统一处理收盘价列表或OHLC K线列表。"""

        if not isinstance(prices, list):
            raise ValueError("历史行情必须是列表")

        if len(prices) < 2:
            raise ValueError("至少需要两条历史行情")

        candles = []

        for index, item in enumerate(prices):

            if isinstance(item, dict):
                raw_values = [
                    item.get("open"),
                    item.get("high"),
                    item.get("low"),
                    item.get("close"),
                ]

                if not all(_valid_number(v) for v in raw_values):
                    raise ValueError(
                        f"第{index + 1}根K线包含无效价格"
                    )

                open_price, high, low, close = [
                    float(v) for v in raw_values
                ]

            else:
                if not _valid_number(item):
                    raise ValueError(
                        f"第{index + 1}条价格格式错误"
                    )

                close = float(item)
                open_price = close
                high = close
                low = close

            values = [
                open_price,
                high,
                low,
                close,
            ]

            if not all(
                math.isfinite(v) and v > 0
                for v in values
            ):
                raise ValueError(
                    f"第{index + 1}条行情包含无效价格"
                )

            if high < max(open_price, close, low):
                raise ValueError(
                    f"第{index + 1}根K线最高价无效"
                )

            if low > min(open_price, close, high):
                raise ValueError(
                    f"第{index + 1}根K线最低价无效"
                )

            normalized = {
                "open": open_price,
                "high": high,
                "low": low,
                "close": close,
            }

            if isinstance(item, dict):
                for key in (
                    "volume",
                    "quote_volume",
                    "taker_buy_volume",
                    "taker_buy_quote_volume",
                ):
                    if key in item:
                        value = item[key]

                        if (
                            not _valid_number(value)
                            or value < 0
                        ):
                            raise ValueError(
                                f"第{index + 1}根K线{key}无效"
                            )

                        normalized[key] = float(value)

                for key in ("open_time", "close_time", "trades"):
                    if key in item:
                        value = item[key]

                        if (
                            isinstance(value, bool)
                            or not isinstance(value, int)
                            or value < 0
                        ):
                            raise ValueError(
                                f"第{index + 1}根K线{key}无效"
                            )

                        normalized[key] = value

            candles.append(normalized)

        has_timestamps = [
            "open_time" in candle or "close_time" in candle
            for candle in candles
        ]

        if any(has_timestamps):
            if not all(
                "open_time" in candle and "close_time" in candle
                for candle in candles
            ):
                raise ValueError("回测K线时间戳必须完整提供")

            durations = [
                candle["close_time"] - candle["open_time"] + 1
                for candle in candles
            ]

            if any(duration <= 0 for duration in durations):
                raise ValueError("回测K线时间区间无效")

            expected_duration = durations[0]

            if any(
                duration != expected_duration
                for duration in durations
            ):
                raise ValueError("回测K线周期长度不一致")

            for index in range(1, len(candles)):
                expected_open_time = (
                    candles[index - 1]["open_time"]
                    + expected_duration
                )

                if candles[index]["open_time"] != expected_open_time:
                    raise ValueError(
                        f"回测K线时间不连续：第{index + 1}根K线"
                    )

        return candles

    def _get_signal(self, strategy, history):
        """获取策略信号，只传递当前及之前的收盘价和已收盘K线。"""

        try:
            signal = strategy(history)
        except Exception as error:
            raise ValueError(
                f"策略执行失败：{error}"
            ) from error

        if isinstance(signal, str):
            signal = {"signal": signal}

        if not isinstance(signal, dict):
            return None

        direction = signal.get("signal")

        if direction not in ("long", "short", "hold"):
            return None

        return signal

    def _open_position(self, signal, candle):
        """计算入场价格、止损和经过费用调整的仓位。"""

        side = signal["signal"]
        reference_price = candle["open"]

        if side == "long":
            entry_price = reference_price * (
                1 + self.slippage_rate
            )
        else:
            entry_price = reference_price * (
                1 - self.slippage_rate
            )

        if not _valid_number(entry_price) or entry_price <= 0:
            return None

        stop_loss = signal.get("stop_loss")

        if stop_loss is None:
            if side == "long":
                stop_loss = entry_price * (
                    1 - self.stop_loss_percent
                )
            else:
                stop_loss = entry_price * (
                    1 + self.stop_loss_percent
                )

        if not _valid_number(stop_loss) or stop_loss <= 0:
            return None

        stop_loss = float(stop_loss)

        if side == "long" and stop_loss >= entry_price:
            return None

        if side == "short" and stop_loss <= entry_price:
            return None

        take_profit = signal.get("take_profit")

        if take_profit is not None:
            if not _valid_number(take_profit) or take_profit <= 0:
                return None

            take_profit = float(take_profit)

            if side == "long" and take_profit <= entry_price:
                return None

            if side == "short" and take_profit >= entry_price:
                return None

        risk_reward_ratio = signal.get("risk_reward_ratio")

        if take_profit is not None:
            if side == "long":
                reward_distance = take_profit - entry_price
                risk_distance = entry_price - stop_loss
            else:
                reward_distance = entry_price - take_profit
                risk_distance = stop_loss - entry_price

            if reward_distance <= 0 or risk_distance <= 0:
                return None

            calculated_ratio = reward_distance / risk_distance

            if not _valid_number(calculated_ratio):
                return None

            # 以真实回测入场执行价重算，不沿用信号生成时的旧比值。
            risk_reward_ratio = calculated_ratio

            minimum_ratio = (
                self.min_altcoin_risk_reward_ratio
                if signal.get("is_altcoin", False)
                else self.min_risk_reward_ratio
            )
            if risk_reward_ratio < minimum_ratio:
                return None

        if risk_reward_ratio is not None:
            if (
                not _valid_number(risk_reward_ratio)
                or risk_reward_ratio <= 0
            ):
                return None

            risk_reward_ratio = float(risk_reward_ratio)

        if side == "short":
            if not self.allow_short:
                return None

            if signal.get("short_approved") is not True:
                return None

        is_altcoin = signal.get("is_altcoin", False)
        if not isinstance(is_altcoin, bool):
            return None

        try:
            sized = calculate_position_size(
                account_balance=self.balance,
                entry_price=reference_price,
                stop_loss=stop_loss,
                risk_percent=self.risk_percent,
                max_position_percent=self.max_position_percent,
                is_altcoin=is_altcoin,
                direction=side,
                fee_rate=self.fee_rate,
                slippage_rate=self.slippage_rate,
            )
        except (ValueError, ArithmeticError, OverflowError):
            return None

        quantity = sized["quantity"]
        notional = quantity * entry_price
        entry_fee = notional * self.fee_rate

        if not all(
            _valid_number(value)
            for value in (quantity, notional, entry_fee)
        ):
            return None

        if quantity <= 0 or entry_fee >= self.balance:
            return None

        # 回测开仓与模拟交易保持一致：必须经过统一交易安全审核。
        if side == "long":
            stop_execution_price = stop_loss * (
                1 - self.slippage_rate
            )
        else:
            stop_execution_price = stop_loss * (
                1 + self.slippage_rate
            )

        audit = check_trade_permission(
            decision=side.upper(),
            current_position=False,
            entry_price=entry_price,
            stop_loss=stop_execution_price,
            risk_amount=sized["risk_amount"],
            account_balance=self.balance,
            is_altcoin=is_altcoin,
            short_approved=signal.get("short_approved", False),
        )

        if not audit["allowed"]:
            return None

        return {
            "side": side,
            "entry_price": entry_price,
            "reference_entry_price": reference_price,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "risk_reward_ratio": risk_reward_ratio,
            "quantity": quantity,
            "entry_fee": entry_fee,
            "risk_amount": sized["risk_amount"],
            "is_altcoin": is_altcoin,
        }

    def _close_position(
        self,
        position,
        reference_exit_price,
        index,
        reason,
    ):
        """平仓并计算手续费、滑点和净盈亏。"""

        if not _valid_number(reference_exit_price):
            raise ValueError("平仓参考价格无效")

        if reference_exit_price <= 0:
            raise ValueError("平仓参考价格必须大于零")

        if position["side"] == "long":
            exit_price = reference_exit_price * (
                1 - self.slippage_rate
            )

            gross_pnl = (
                exit_price - position["entry_price"]
            ) * position["quantity"]

        else:
            exit_price = reference_exit_price * (
                1 + self.slippage_rate
            )

            gross_pnl = (
                position["entry_price"] - exit_price
            ) * position["quantity"]

        exit_fee = (
            exit_price
            * position["quantity"]
            * self.fee_rate
        )

        total_fees = position["entry_fee"] + exit_fee
        net_pnl = gross_pnl - total_fees
        new_balance = self.balance + net_pnl

        if not all(
            _valid_number(v)
            for v in (
                exit_price,
                gross_pnl,
                exit_fee,
                total_fees,
                net_pnl,
                new_balance,
            )
        ):
            raise ValueError("平仓计算出现无效数值")

        # 简化现货式空单研究回测允许显式记录负余额（未覆盖保证金强平）。
        # 负余额代表理论负债：回测必须保留该结果，而不是抛异常丢失整段风险数据。
        # 账户净值归零或为负后，run() 会停止所有后续开仓。
        # 保留原始计算精度，避免多笔交易累计舍入误差。
        self.balance = new_balance
        self.bankrupt = self.balance <= 0

        self.trades.append({
            "index": index,
            "entry_index": position.get("entry_index"),
            "side": position["side"],
            "entry_price": position["entry_price"],
            "reference_entry_price": position["reference_entry_price"],
            "exit_price": exit_price,
            "reference_exit_price": reference_exit_price,
            "stop_loss": position["stop_loss"],
            "take_profit": position.get("take_profit"),
            "risk_reward_ratio": position.get("risk_reward_ratio"),
            "quantity": position["quantity"],
            "risk_amount": position["risk_amount"],
            "gross_pnl": gross_pnl,
            "entry_fee": position["entry_fee"],
            "exit_fee": exit_fee,
            "fees": total_fees,
            "net_pnl": net_pnl,
            "balance": self.balance,
            "bankrupt": self.bankrupt,
            "reason": reason,
            "is_altcoin": position.get("is_altcoin", False),
        })

    def _calculate_equity(self, position, close_price):
        """计算当前K线收盘时的账户净值。"""

        if position is None:
            return self.balance

        if position["side"] == "long":
            estimated_exit = close_price * (
                1 - self.slippage_rate
            )

            gross_pnl = (
                estimated_exit - position["entry_price"]
            ) * position["quantity"]

        else:
            estimated_exit = close_price * (
                1 + self.slippage_rate
            )

            gross_pnl = (
                position["entry_price"] - estimated_exit
            ) * position["quantity"]

        estimated_exit_fee = (
            estimated_exit
            * position["quantity"]
            * self.fee_rate
        )

        equity = (
            self.balance
            + gross_pnl
            - position["entry_fee"]
            - estimated_exit_fee
        )

        if not _valid_number(equity):
            raise ValueError("账户净值出现无效数值")

        return equity

    def run(self, prices, strategy):
        """执行历史回测。

        策略在当前K线收盘后产生信号，
        下一根K线开盘时尝试成交。

        止损发生后，跳过下一根完整K线的信号生成，
        观察结束后才允许产生新的交易信号。

        strategy接收截至当前的收盘价列表；同时可通过history.klines
        访问截至当前的完整已收盘OHLCV K线，不包含未来数据。

        做空需要：
            {
                "signal": "short",
                "stop_loss": 价格,
                "short_approved": True
            }
        """

        if not callable(strategy):
            raise ValueError("strategy必须是可调用函数")

        self._reset()

        candles = self._normalize_prices(prices)

        closes = [
            candle["close"]
            for candle in candles
        ]

        position = None
        pending_signal = None
        total_candles = len(candles)

        # 止损后允许重新产生信号的最早K线索引。
        cooldown_until_index = -1

        for index, candle in enumerate(candles):

            # 使用上一根K线收盘后产生的信号，
            # 在当前K线开盘时尝试成交。
            if (
                pending_signal is not None
                and position is None
                and self.balance > 0
            ):
                position = self._open_position(
                    pending_signal,
                    candle,
                )
                if position is not None:
                    position["entry_index"] = index

            pending_signal = None

            stopped_out = False

            # 同一根K线同时触及止损和止盈时，保守地假设止损先成交。
            if position is not None:
                stop_loss = position["stop_loss"]
                take_profit = position.get("take_profit")

                if position["side"] == "long":
                    stop_triggered = candle["low"] <= stop_loss
                    take_profit_triggered = (
                        take_profit is not None
                        and candle["high"] >= take_profit
                    )

                    if stop_triggered:
                        reference_exit = min(
                            candle["open"],
                            stop_loss,
                        )

                        self._close_position(
                            position,
                            reference_exit,
                            index,
                            "stop_loss",
                        )

                        position = None
                        stopped_out = True

                    elif take_profit_triggered:
                        reference_exit = max(
                            candle["open"],
                            take_profit,
                        )

                        self._close_position(
                            position,
                            reference_exit,
                            index,
                            "take_profit",
                        )

                        position = None

                else:
                    stop_triggered = candle["high"] >= stop_loss
                    take_profit_triggered = (
                        take_profit is not None
                        and candle["low"] <= take_profit
                    )

                    if stop_triggered:
                        reference_exit = max(
                            candle["open"],
                            stop_loss,
                        )

                        self._close_position(
                            position,
                            reference_exit,
                            index,
                            "stop_loss",
                        )

                        position = None
                        stopped_out = True

                    elif take_profit_triggered:
                        reference_exit = min(
                            candle["open"],
                            take_profit,
                        )

                        self._close_position(
                            position,
                            reference_exit,
                            index,
                            "take_profit",
                        )

                        position = None

            # 止损后观察下一根完整K线。
            if stopped_out:
                cooldown_until_index = index + 1

            # 最后一根K线收盘时，仍持有仓位则平仓。
            if index == total_candles - 1 and position is not None:

                self._close_position(
                    position,
                    candle["close"],
                    index,
                    "end_of_data",
                )

                position = None

            # 逐根K线记录账户净值。
            equity = self._calculate_equity(
                position,
                candle["close"],
            )

            self.equity_curve.append(round(equity, 8))

            # 当前K线收盘后产生下一根K线的交易信号。
            # 止损后的观察K线不允许产生新信号。
            if (
                index < total_candles - 1
                and position is None
                and self.balance > 0
                and index >= cooldown_until_index
            ):

                history = StrategyHistory(
                    closes[:index + 1],
                    candles[:index + 1],
                )

                signal = self._get_signal(
                    strategy,
                    history,
                )

                if signal is not None and signal["signal"] != "hold":
                    pending_signal = signal

        return {
            "initial_balance": round(self.initial_balance, 8),
            "final_balance": round(self.balance, 8),
            "net_profit": round(
                self.balance - self.initial_balance,
                8,
            ),
            "bankrupt": self.bankrupt,
            "total_trades": len(self.trades),
            "trades": self.trades,
            "equity_curve": self.equity_curve,
        }
