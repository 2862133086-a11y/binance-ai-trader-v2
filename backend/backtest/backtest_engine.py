"""历史行情回测引擎。"""


class BacktestEngine:

    def __init__(
        self,
        initial_balance=200.0,
        fee_rate=0.001,
    ):
        if initial_balance <= 0:
            raise ValueError("初始资金必须大于零")

        if not 0 <= fee_rate < 1:
            raise ValueError("手续费率无效")

        self.initial_balance = initial_balance
        self.balance = initial_balance
        self.fee_rate = fee_rate
        self.trades = []

    def run(self, prices, strategy):
        """根据策略信号执行历史回测。"""

        if not isinstance(prices, list):
            raise ValueError("历史价格必须是列表")

        for index, price in enumerate(prices):
            price = float(price)

            if price <= 0:
                continue

            signal = strategy(prices[:index + 1])

            if signal not in ("long", "short", "hold"):
                continue

            if signal == "hold":
                continue

            if index + 1 >= len(prices):
                break

            exit_price = float(prices[index + 1])

            if exit_price <= 0:
                continue

            quantity = self.balance * 0.1 / price

            entry_fee = price * quantity * self.fee_rate
            exit_fee = exit_price * quantity * self.fee_rate

            if signal == "long":
                pnl = (exit_price - price) * quantity
            else:
                pnl = (price - exit_price) * quantity

            net_pnl = pnl - entry_fee - exit_fee

            self.balance += net_pnl

            self.trades.append({
                "index": index,
                "side": signal,
                "entry_price": price,
                "exit_price": exit_price,
                "quantity": quantity,
                "net_pnl": net_pnl,
                "balance": self.balance,
            })

        return {
            "initial_balance": self.initial_balance,
            "final_balance": round(self.balance, 4),
            "net_profit": round(
                self.balance - self.initial_balance, 4
            ),
            "total_trades": len(self.trades),
            "trades": self.trades,
        }
