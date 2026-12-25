"""AI 智能交易系统统一风险管理模块。"""

import math
from dataclasses import dataclass

from backend.risk.position_sizer import (
    MAX_ALTCOIN_POSITION_PERCENT,
    MAX_ALTCOIN_RISK_PERCENT,
    calculate_position_size as calculate_sized_position,
)


MAX_RISK_LIMIT = 0.005
MAX_POSITION_LIMIT = 0.20
MAX_LEVERAGE_LIMIT = 3.0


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
    max_leverage: float = 3.0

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
            raise ValueError("项目最大杠杆不能超过3倍")


def calculate_position_size(
    balance: float,
    entry_price: float,
    stop_loss: float,
    risk_ratio: float = 0.005,
    max_position_ratio: float = 0.20,
    config=None,
    is_altcoin: bool = False,
    direction=None,
    fee_rate: float = 0.0,
    slippage_rate: float = 0.0,
) -> float:
    """通过统一仓位模块计算数量，保留旧接口与浮点数返回值。

    普通币单笔风险上限为账户资金的 0.5%，名义仓位上限为 20%。
    山寨币单笔风险上限为账户资金的 0.25%，名义仓位上限为 5%。

    direction 可选；提供 long 或 short 时会额外校验止损方向。
    """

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

    if not isinstance(is_altcoin, bool):
        raise ValueError("is_altcoin 必须是布尔值")

    if direction is not None and direction not in ("long", "short"):
        raise ValueError("direction 必须是 long 或 short")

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

    # 在进入统一计算模块前再次施加山寨币上限，避免配置放宽限制。
    if is_altcoin:
        risk_ratio = min(risk_ratio, MAX_ALTCOIN_RISK_PERCENT)
        max_position_ratio = min(
            max_position_ratio,
            MAX_ALTCOIN_POSITION_PERCENT,
        )

    result = calculate_sized_position(
        account_balance=balance,
        entry_price=entry_price,
        stop_loss=stop_loss,
        risk_percent=risk_ratio,
        max_position_percent=max_position_ratio,
        is_altcoin=is_altcoin,
        altcoin_position_limit=MAX_ALTCOIN_POSITION_PERCENT,
        direction=direction,
        fee_rate=fee_rate,
        slippage_rate=slippage_rate,
    )

    return result["quantity"]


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
    max_leverage: float = 3.0,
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
