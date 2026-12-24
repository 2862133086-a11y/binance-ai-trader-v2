"""AI 模拟交易核心模块。

支持：
1. 单仓位管理
2. 开仓和平仓手续费
3. 开仓和平仓滑点
4. 自动止损监控
5. 普通币种和山寨币仓位限制
6. 单笔风险审核
7. 交易历史记录
8. 交易安全审核

注意：当前版本不模拟杠杆、保证金和强平。
"""

import math
from dataclasses import dataclass, field

from backend.risk.position_sizer import (
    MAX_ALTCOIN_POSITION_PERCENT,
    MAX_POSITION_PERCENT,
)
from backend.risk.trade_guard import check_trade_permission
from backend.risk.account_risk import AccountRiskManager


MAX_POSITION_RATIO = MAX_POSITION_PERCENT
MAX_ALTCOIN_POSITION_RATIO = MAX_ALTCOIN_POSITION_PERCENT


def _valid_number(value):
    """检查有限数字，拒绝 bool 和无法转换的极大整数。"""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False

    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


@dataclass
class Position:
    symbol: str
    side: str
    quantity: float
    entry_price: float
    stop_loss: float
    entry_fee: float
    entry_reference_price: float
    entry_slippage: float
    is_altcoin: bool = False


@dataclass
class PaperTrader:
    initial_balance: float = 200.0
    fee_rate: float = 0.001
    slippage_rate: float = 0.0005
    max_daily_loss_percent: float = 0.02
    max_consecutive_losses: int = 3

    balance: float = field(init=False)
    account_risk_manager: AccountRiskManager = field(init=False)
    position: Position | None = field(default=None, init=False)
    history: list = field(default_factory=list, init=False)

    def __post_init__(self):
        if not _valid_number(self.initial_balance):
            raise ValueError("初始资金必须是有效数字")

        if not _valid_number(self.fee_rate):
            raise ValueError("手续费比例无效")

        if not _valid_number(self.slippage_rate):
            raise ValueError("滑点比例无效")

        self.initial_balance = float(self.initial_balance)
        self.fee_rate = float(self.fee_rate)
        self.slippage_rate = float(self.slippage_rate)

        if self.initial_balance <= 0:
            raise ValueError("初始资金必须大于零")

        if not 0 <= self.fee_rate <= 0.01:
            raise ValueError("手续费比例必须在0到1%之间")

        if not 0 <= self.slippage_rate <= 0.02:
            raise ValueError("滑点比例必须在0到2%之间")

        self.balance = self.initial_balance
        self.account_risk_manager = AccountRiskManager(
            max_daily_loss_percent=self.max_daily_loss_percent,
            max_consecutive_losses=self.max_consecutive_losses,
        )

    def open_position(
        self,
        symbol,
        side,
        quantity,
        entry_price,
        stop_loss,
        is_altcoin=False,
        short_approved=False,
    ):
        """开设模拟仓位，必须通过风险审核。"""

        if self.position is not None:
            raise ValueError("当前已有持仓，不能重复开仓")

        account_risk = self.account_risk_manager.can_open(
            self.balance
        )
        if not account_risk["allowed"]:
            raise ValueError(account_risk["reason"])

        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("交易币种名称无效")

        symbol = symbol.strip().upper()

        if not isinstance(side, str) or side not in ("long", "short"):
            raise ValueError("交易方向无效")

        if not isinstance(is_altcoin, bool):
            raise ValueError("山寨币标记必须是布尔值")

        if not isinstance(short_approved, bool):
            raise ValueError("做空审核状态必须是布尔值")

        values = (quantity, entry_price, stop_loss)

        if not all(_valid_number(value) for value in values):
            raise ValueError("交易参数必须是有效数字")

        quantity = float(quantity)
        entry_price = float(entry_price)
        stop_loss = float(stop_loss)

        if quantity <= 0 or entry_price <= 0 or stop_loss <= 0:
            raise ValueError("交易参数必须大于零")

        # 先检查参考价格下的止损方向，防止滑点掩盖错误方向。
        if side == "long" and stop_loss >= entry_price:
            raise ValueError("多单止损必须低于入场参考价格")

        if side == "short" and stop_loss <= entry_price:
            raise ValueError("空单止损必须高于入场参考价格")

        # 模拟不利的开仓滑点。
        if side == "long":
            execution_price = entry_price * (
                1 + self.slippage_rate
            )
            stop_execution_price = stop_loss * (
                1 - self.slippage_rate
            )
            decision = "LONG"
        else:
            execution_price = entry_price * (
                1 - self.slippage_rate
            )
            stop_execution_price = stop_loss * (
                1 + self.slippage_rate
            )
            decision = "SHORT"

        if not all(
            _valid_number(value) and value > 0
            for value in (execution_price, stop_execution_price)
        ):
            raise ValueError("滑点后的价格无效")

        # 仓位名义价值。
        notional = quantity * execution_price

        if not _valid_number(notional) or notional <= 0:
            raise ValueError("仓位名义价值无效")

        # 普通币种最多占账户资金20%；山寨币最多占5%。
        position_limit = self.balance * MAX_POSITION_RATIO

        if is_altcoin:
            position_limit = min(
                position_limit,
                self.balance * MAX_ALTCOIN_POSITION_RATIO,
            )

        if not _valid_number(position_limit):
            raise ValueError("仓位上限计算异常")

        if notional > position_limit:
            raise ValueError("仓位超过账户允许的最大限制")

        # 计算到达止损价时的预估亏损。
        if side == "long":
            gross_risk = (
                execution_price - stop_execution_price
            ) * quantity
        else:
            gross_risk = (
                stop_execution_price - execution_price
            ) * quantity

        # 将开仓和平仓手续费都纳入风险预算。
        entry_fee = notional * self.fee_rate
        estimated_exit_fee = (
            stop_execution_price * quantity * self.fee_rate
        )

        risk_amount = (
            gross_risk + entry_fee + estimated_exit_fee
        )

        if not _valid_number(risk_amount) or risk_amount <= 0:
            raise ValueError("预估交易风险无效")

        # 强制经过最后一道交易安全审核。
        audit = check_trade_permission(
            decision=decision,
            current_position=self.position is not None,
            entry_price=execution_price,
            stop_loss=stop_execution_price,
            risk_amount=risk_amount,
            account_balance=self.balance,
            is_altcoin=is_altcoin,
            short_approved=short_approved,
        )

        if not audit["allowed"]:
            raise ValueError(audit["reason"])

        # 检查手续费扣除后的账户余额。
        if entry_fee >= self.balance:
            raise ValueError("账户余额不足以支付开仓手续费")

        new_balance = self.balance - entry_fee

        if not _valid_number(new_balance) or new_balance < 0:
            raise ValueError("开仓后账户余额异常")

        entry_slippage = abs(
            execution_price - entry_price
        ) * quantity

        if not _valid_number(entry_slippage):
            raise ValueError("开仓滑点计算异常")

        # 所有检查通过后，才正式更新账户状态。
        position = Position(
            symbol=symbol,
            side=side,
            quantity=quantity,
            entry_price=execution_price,
            stop_loss=stop_loss,
            entry_fee=entry_fee,
            entry_reference_price=entry_price,
            entry_slippage=entry_slippage,
            is_altcoin=is_altcoin,
        )

        self.balance = new_balance
        self.position = position

        return position

    def close_position(self, exit_price, reason="manual"):
        """平仓并计算手续费、滑点和盈亏。"""

        if self.position is None:
            raise ValueError("当前没有持仓")

        if not _valid_number(exit_price):
            raise ValueError("平仓价格无效")

        exit_price = float(exit_price)

        if exit_price <= 0:
            raise ValueError("平仓价格必须大于零")

        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("平仓原因无效")

        p = self.position

        # 模拟不利的平仓滑点。
        if p.side == "long":
            execution_price = exit_price * (
                1 - self.slippage_rate
            )
        else:
            execution_price = exit_price * (
                1 + self.slippage_rate
            )

        if not _valid_number(execution_price) or execution_price <= 0:
            raise ValueError("滑点后的平仓价格无效")

        if p.side == "long":
            gross_pnl = (
                execution_price - p.entry_price
            ) * p.quantity
        else:
            gross_pnl = (
                p.entry_price - execution_price
            ) * p.quantity

        exit_fee = (
            execution_price * p.quantity * self.fee_rate
        )

        total_fees = p.entry_fee + exit_fee
        net_pnl = gross_pnl - total_fees

        # 开仓手续费已扣除，这里只扣平仓手续费。
        new_balance = self.balance + gross_pnl - exit_fee

        exit_slippage = abs(
            execution_price - exit_price
        ) * p.quantity

        calculated_values = (
            gross_pnl,
            exit_fee,
            total_fees,
            net_pnl,
            new_balance,
            exit_slippage,
        )

        if not all(_valid_number(value) for value in calculated_values):
            raise ValueError("平仓计算结果异常，拒绝更新账户")

        if new_balance < 0:
            raise ValueError("平仓后账户余额不能为负数")

        result = {
            "symbol": p.symbol,
            "side": p.side,
            "quantity": p.quantity,
            "entry_price": p.entry_price,
            "entry_reference_price": p.entry_reference_price,
            "exit_price": execution_price,
            "exit_reference_price": exit_price,
            "stop_loss": p.stop_loss,
            "gross_pnl": round(gross_pnl, 8),
            "entry_fee": round(p.entry_fee, 8),
            "exit_fee": round(exit_fee, 8),
            "fees": round(total_fees, 8),
            "entry_slippage": round(p.entry_slippage, 8),
            "exit_slippage": round(exit_slippage, 8),
            "net_pnl": round(net_pnl, 8),
            "balance": round(new_balance, 8),
            "reason": reason.strip(),
            "is_altcoin": p.is_altcoin,
        }

        self.balance = new_balance
        self.history.append(result)
        self.position = None
        self.account_risk_manager.record_trade(net_pnl)

        return result

    def update_price(self, symbol, market_price):
        """更新行情，并自动检查是否触发止损。"""

        if self.position is None:
            return None

        if not isinstance(symbol, str):
            raise ValueError("币种名称无效")

        symbol = symbol.strip().upper()

        if symbol != self.position.symbol:
            return None

        if not _valid_number(market_price):
            raise ValueError("实时行情价格无效")

        market_price = float(market_price)

        if market_price <= 0:
            raise ValueError("实时行情价格必须大于零")

        p = self.position

        if p.side == "long":
            if market_price <= p.stop_loss:
                return self.close_position(
                    market_price,
                    reason="stop_loss",
                )

        elif p.side == "short":
            if market_price >= p.stop_loss:
                return self.close_position(
                    market_price,
                    reason="stop_loss",
                )

        return None
