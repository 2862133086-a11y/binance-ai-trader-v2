"""AI 模拟交易核心模块。"""

from dataclasses import dataclass, field


@dataclass
class Position:
    symbol: str
    side: str
    quantity: float
    entry_price: float
    stop_loss: float
    entry_fee: float


@dataclass
class PaperTrader:
    initial_balance: float = 200.0
    fee_rate: float = 0.001

    balance: float = field(init=False)
    position: Position | None = field(default=None, init=False)
    history: list = field(default_factory=list, init=False)

    def __post_init__(self):
        self.balance = self.initial_balance

    def open_position(
        self,
        symbol,
        side,
        quantity,
        entry_price,
        stop_loss,
    ):
        if self.position is not None:
            raise ValueError("当前已有持仓，不能重复开仓")

        if side not in ("long", "short"):
            raise ValueError("交易方向无效")

        if min(quantity, entry_price, stop_loss) <= 0:
            raise ValueError("交易参数必须大于零")

        if side == "long" and stop_loss >= entry_price:
            raise ValueError("多单止损必须低于入场价")

        if side == "short" and stop_loss <= entry_price:
            raise ValueError("空单止损必须高于入场价")

        notional = quantity * entry_price
        fee = notional * self.fee_rate

        if notional + fee > self.balance:
            raise ValueError("模拟账户余额不足")

        self.balance -= fee

        self.position = Position(
            symbol=symbol,
            side=side,
            quantity=quantity,
            entry_price=entry_price,
            stop_loss=stop_loss,
            entry_fee=fee,
        )

        return self.position

    def close_position(self, exit_price):
        if self.position is None:
            raise ValueError("当前没有持仓")

        if exit_price <= 0:
            raise ValueError("平仓价格无效")

        p = self.position

        if p.side == "long":
            gross_pnl = (
                exit_price - p.entry_price
            ) * p.quantity
        else:
            gross_pnl = (
                p.entry_price - exit_price
            ) * p.quantity

        exit_fee = exit_price * p.quantity * self.fee_rate

        net_pnl = gross_pnl - p.entry_fee - exit_fee

        self.balance += gross_pnl - exit_fee

        result = {
            "symbol": p.symbol,
            "side": p.side,
            "entry_price": p.entry_price,
            "exit_price": exit_price,
            "gross_pnl": gross_pnl,
            "fees": p.entry_fee + exit_fee,
            "net_pnl": net_pnl,
            "balance": self.balance,
        }

        self.history.append(result)
        self.position = None

        return result
