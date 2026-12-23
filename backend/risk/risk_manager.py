
"""AI 智能交易系统统一风险管理模块。"""

import math
from dataclasses import dataclass


MAX_RISK_LIMIT = 0.005
MAX_POSITION_LIMIT = 0.20
MAX_LEVERAGE_LIMIT = 5.0


def _valid_number(value):
    """检查是否为有限数字，拒绝 bool 和超大整数。"""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False

    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


@dataclass
class RiskConfig:
    """统一风险控制参数。"""

    max_risk_per_trade: float = 0.005
    max_position_ratio: float = 0.20
    max_leverage: float = 5.0

    def __post_init__(self):
        if not _valid_number(self.max_risk_per_trade):
            raise ValueError("单笔风险比例无效")

        if not _valid_number(self.max_position_ratio):
            raise ValueError("最大仓位比例无效")

        if not _valid_number(self.max_leverage):
            raise ValueError("最大杠杆无效")

        if not 0 < self.max_risk_per_trade <= MAX_RISK_LIMIT:
            raise ValueError("单笔风险不能超过账户资金的0.5%")

        if not 0 < self.max_position_ratio <= MAX_POSITION_LIMIT:
            raise ValueError("最大仓位不能超过账户资金的20%")

        if not 0 < self.max_leverage <= MAX_LEVERAGE_LIMIT:
            raise ValueError("最大杠杆不能超过5倍")


def calculate_position_size(
    balance: float,
    entry_price: float,
    stop_loss: float,
    risk_ratio: float = 0.005,
    max_position_ratio: float = 0.20,
    config=None,
) -> float:
    """根据止损距离计算允许开仓数量。"""

    if not all(
        _valid_number(value)
        for value in (balance, entry_price, stop_loss)
    ):
        raise ValueError("账户余额、入场价格和止损价格必须是有效数字")

    if balance <= 0 or entry_price <= 0 or stop_loss <= 0:
        raise ValueError("账户余额和价格必须大于零")

    if stop_loss == entry_price:
        raise ValueError("止损价格不能等于入场价格")

    if not _valid_number(risk_ratio):
        raise ValueError("风险比例无效")

    if not _valid_number(max_position_ratio):
        raise ValueError("仓位比例无效")

    if not 0 < risk_ratio <= MAX_RISK_LIMIT:
        raise ValueError("单笔风险比例不能超过0.5%")

    if not 0 < max_position_ratio <= MAX_POSITION_LIMIT:
        raise ValueError("仓位比例不能超过20%")

    if config is not None:
        if not isinstance(config, RiskConfig):
            raise TypeError("config 必须是 RiskConfig")

        risk_ratio = min(
            risk_ratio,
            config.max_risk_per_trade,
        )

        max_position_ratio = min(
            max_position_ratio,
            config.max_position_ratio,
        )

    risk_amount = balance * risk_ratio
    loss_per_unit = abs(entry_price - stop_loss)

    if not _valid_number(risk_amount) or not _valid_number(loss_per_unit):
        raise ValueError("风险金额或止损距离无效")

    if loss_per_unit <= 0:
        raise ValueError("止损距离必须大于零")

    position_by_risk = risk_amount / loss_per_unit

    position_by_limit = (
        balance * max_position_ratio / entry_price
    )

    quantity = min(
        position_by_risk,
        position_by_limit,
    )

    if not _valid_number(quantity) or quantity <= 0:
        raise ValueError("计算出的仓位数量无效")

    return quantity


def check_trade_risk(
    entry_price: float,
    stop_loss: float,
    side: str,
) -> bool:
    """检查入场价格和止损方向是否正确。"""

    if not _valid_number(entry_price):
        return False

    if not _valid_number(stop_loss):
        return False

    if entry_price <= 0 or stop_loss <= 0:
        return False

    if side == "long":
        return stop_loss < entry_price

    if side == "short":
        return stop_loss > entry_price

    return False


def check_leverage(
    leverage: float,
    max_leverage: float = 5.0,
    config=None,
) -> bool:
    """检查杠杆是否在允许范围内。"""

    if not _valid_number(leverage):
        return False

    if not _valid_number(max_leverage):
        return False

    if max_leverage <= 0 or max_leverage > MAX_LEVERAGE_LIMIT:
        return False

    if config is not None:
        if not isinstance(config, RiskConfig):
            return False

        max_leverage = min(
            max_leverage,
            config.max_leverage,
        )

    return 0 < leverage <= max_leverage
