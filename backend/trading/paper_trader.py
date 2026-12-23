
"""AI 模拟交易核心模块。

支持：
1. 单仓位管理
2. 开仓和平仓手续费
3. 开仓和平仓滑点
4. 自动止损监控
5. 普通币种和山寨币仓位限制
6. 交易历史记录

注意：当前版本不模拟杠杆、保证金和强平。
"""

import math
from dataclasses import dataclass, field


MAX_POSITION_RATIO = 0.20
MAX_ALTCOIN_POSITION_RATIO = 0.05


def _valid_number(value):
    """检查是否为有限数字，拒绝 bool。"""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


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

    balance: float = field(init=False)
    position: Position | None = field(default=None, init=False)
    history: list = field(default_factory=list, init=False)

    def __post_init__(self):
        if not _valid_number(self.initial_balance):
            raise ValueError("初始资金必须是有效数字")

        if self.initial_balance <= 0:
            raise ValueError("初始资金必须大于零")

        if not _valid_number(self.fee_rate):
            raise ValueError("手续费比例无效")

        if not 0 <= self.fee_rate <= 0.01:
            raise ValueError("手续费比例必须在0到1%之间")

        if not _valid_number(self.slippage_rate):
            raise ValueError("滑点比例无效")

        if not 0 <= self.slippage_rate <= 0.02:
            raise ValueError("滑点比例必须在0到2%之间")

        self.balance = float(self.initial_balance)

    def open_position(
        self,
        symbol,
        side,
        quantity,
        entry_price,
        stop_loss,
        is_altcoin=False,
    ):
        """开设模拟仓位。"""

        if self.position is not None:
            raise ValueError("当前已有持仓，不能重复开仓")

        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("交易币种名称无效")

        symbol = symbol.strip().upper()

        if side not in ("long", "short"):
            raise ValueError("交易方向无效")

        if not isinstance(is_altcoin, bool):
            raise ValueError("山寨币标记必须是布尔值")

        values = [quantity, entry_price, stop_loss]

        if not all(_valid_number(value) for value in values):
            raise ValueError("交易参数必须是有效数字")

        if quantity <= 0 or entry_price <= 0 or stop_loss <= 0:
            raise ValueError("交易参数必须大于零")

        # 模拟不利的开仓滑点
        if side == "long":
            execution_price = entry_price * (
                1 + self.slippage_rate
            )

            if stop_loss >= execution_price:
                raise ValueError("多单止损必须低于实际入场价格")

        else:
            execution_price = entry_price * (
                1 - self.slippage_rate
            )

            if execution_price <= 0:
                raise ValueError("滑点后的入场价格无效")

            if stop_loss <= execution_price:
                raise ValueError("空单止损必须高于实际入场价格")

        notional = quantity * execution_price

        if not _valid_number(notional) or notional <= 0:
            raise ValueError("仓位名义价值无效")

        # 普通币种最多占账户资金20%
        position_limit = (
            self.balance * MAX_POSITION_RATIO
        )

        # 山寨币最多占账户资金5%
        if is_altcoin:
            position_limit = min(
                position_limit,
                self.balance * MAX_ALTCOIN_POSITION_RATIO,
            )

        if notional > position_limit:
            raise ValueError("仓位超过账户允许的最大限制")

        entry_fee = notional * self.fee_rate

        if entry_fee >= self.balance:
            raise ValueError("账户余额不足以支付开仓手续费")

        # 扣除开仓手续费
        self.balance -= entry_fee

        entry_slippage = abs(
            execution_price - entry_price
        ) * quantity

        self.position = Position(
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

        return self.position

    def close_position(self, exit_price, reason="manual"):
        """平仓并计算手续费、滑点和盈亏。"""

        if self.position is None:
            raise ValueError("当前没有持仓")

        if not _valid_number(exit_price) or exit_price <= 0:
            raise ValueError("平仓价格无效")

        if not isinstance(reason, str) or not reason:
            raise ValueError("平仓原因无效")

        p = self.position

        # 模拟不利的平仓滑点
        if p.side == "long":
            execution_price = exit_price * (
                1 - self.slippage_rate
            )
        else:
            execution_price = exit_price * (
                1 + self.slippage_rate
            )

        if execution_price <= 0:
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

        # 开仓手续费已在开仓时扣除
        net_pnl = gross_pnl - total_fees

        new_balance = self.balance + gross_pnl - exit_fee

        exit_slippage = abs(
            execution_price - exit_price
        ) * p.quantity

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
            "reason": reason,
            "is_altcoin": p.is_altcoin,
        }

        self.balance = new_balance
        self.history.append(result)
        self.position = None

        return result

    def update_price(self, symbol, market_price):
        """更新行情，并自动检查是否触发止损。

        未触发止损：返回 None。
        触发止损：返回平仓结果。
        """

        if self.position is None:
            return None

        if not isinstance(symbol, str):
            raise ValueError("币种名称无效")

        symbol = symbol.strip().upper()

        if symbol != self.position.symbol:
            return None

        if not _valid_number(market_price) or market_price <= 0:
            raise ValueError("实时行情价格无效")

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
