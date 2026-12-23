"""AI 智能交易系统风险管理模块。"""

from dataclasses import dataclass


@dataclass
class RiskConfig:
    """风险控制参数。"""
    max_risk_per_trade: float = 0.005
    max_position_ratio: float = 0.20
    max_leverage: float = 5.0


def calculate_position_size(
    balance: float,
    entry_price: float,
    stop_loss: float,
    risk_ratio: float = 0.005,
    max_position_ratio: float = 0.20,
) -> float:
    """根据止损距离计算允许开仓数量。"""

    if balance <= 0 or entry_price <= 0:
        raise ValueError("账户余额和入场价格必须大于零")

    if not 0 < risk_ratio <= 1:
        raise ValueError("风险比例必须在0到1之间")

    if not 0 < max_position_ratio <= 1:
        raise ValueError("仓位比例必须在0到1之间")

    if stop_loss <= 0 or stop_loss == entry_price:
        raise ValueError("止损价格无效")

    risk_amount = balance * risk_ratio
    loss_per_unit = abs(entry_price - stop_loss)

    position_by_risk = risk_amount / loss_per_unit
    position_by_limit = (
        balance * max_position_ratio / entry_price
    )

    return min(position_by_risk, position_by_limit)


def check_trade_risk(
    entry_price: float,
    stop_loss: float,
    side: str,
) -> bool:
    """检查止损方向是否正确。"""

    if entry_price <= 0 or stop_loss <= 0:
        return False

    if side == "long":
        return stop_loss < entry_price

    if side == "short":
        return stop_loss > entry_price

    return False


def check_leverage(leverage: float, max_leverage: float = 5.0) -> bool:
    """检查杠杆是否超过限制。"""

    return 0 < leverage <= max_leverage
