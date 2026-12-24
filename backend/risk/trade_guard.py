"""交易安全审核模块。

所有模拟开仓操作必须经过本模块审核。
本模块不执行下单。
"""

import math

from backend.risk.position_sizer import (
    MAX_ALTCOIN_RISK_PERCENT,
    MAX_RISK_PERCENT,
)


def _valid_number(value):
    """检查是否为有限数字，拒绝 bool 和无法转换的极大数字。"""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False

    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


def _deny(reason):
    """统一生成拒绝结果。"""
    return {
        "allowed": False,
        "reason": reason,
    }


def check_trade_permission(
    decision,
    current_position,
    entry_price,
    stop_loss,
    risk_amount,
    account_balance,
    is_altcoin=False,
    short_approved=False,
):
    """开仓前的最后风险审核。

    decision:
        LONG / SHORT / HOLD

    current_position:
        True 表示已有持仓，False 表示没有持仓。

    is_altcoin:
        是否为山寨币。

    short_approved:
        是否通过做空专项审核。
    """

    # 1. 检查交易信号
    if not isinstance(decision, str):
        return _deny("交易信号无效")

    if decision not in ("LONG", "SHORT", "HOLD"):
        return _deny("交易信号无效")

    if decision == "HOLD":
        return _deny("当前信号为观望")

    # 2. 检查持仓状态
    if not isinstance(current_position, bool):
        return _deny("当前持仓状态无效")

    if current_position:
        return _deny("已有持仓，不允许同时开设新仓位")

    # 3. 检查标记参数
    if not isinstance(is_altcoin, bool):
        return _deny("山寨币标记无效")

    if not isinstance(short_approved, bool):
        return _deny("做空审核状态无效")

    # 4. 检查数值参数
    values = (
        entry_price,
        stop_loss,
        risk_amount,
        account_balance,
    )

    if not all(_valid_number(value) for value in values):
        return _deny("交易参数缺失或包含无效数字")

    try:
        entry_price = float(entry_price)
        stop_loss = float(stop_loss)
        risk_amount = float(risk_amount)
        account_balance = float(account_balance)
    except (OverflowError, TypeError, ValueError):
        return _deny("交易参数无法安全转换")

    if not all(
        math.isfinite(value) and value > 0
        for value in (
            entry_price,
            stop_loss,
            risk_amount,
            account_balance,
        )
    ):
        return _deny("交易参数必须是大于零的有限数字")

    # 5. 检查止损方向
    if decision == "LONG" and stop_loss >= entry_price:
        return _deny("做多止损必须低于入场价格")

    if decision == "SHORT" and stop_loss <= entry_price:
        return _deny("做空止损必须高于入场价格")

    # 6. 检查单笔风险
    max_risk = account_balance * MAX_RISK_PERCENT

    if not math.isfinite(max_risk) or max_risk <= 0:
        return _deny("账户风险额度计算异常")

    if risk_amount > max_risk:
        return _deny("单笔风险超过账户资金的0.5%")

    # 7. 山寨币额外风险限制
    if is_altcoin:
        altcoin_max_risk = (
            account_balance * MAX_ALTCOIN_RISK_PERCENT
        )

        if (
            not math.isfinite(altcoin_max_risk)
            or altcoin_max_risk <= 0
        ):
            return _deny("山寨币风险额度计算异常")

        if risk_amount > altcoin_max_risk:
            return _deny("山寨币单笔风险超过账户资金的0.25%")

    # 8. 做空专项审核
    if decision == "SHORT" and not short_approved:
        return _deny("做空尚未通过专项审核")

    # 9. 计算实际风险比例
    actual_risk_percent = risk_amount / account_balance

    if not math.isfinite(actual_risk_percent):
        return _deny("风险比例计算异常")

    # 10. 审核通过
    return {
        "allowed": True,
        "reason": "通过基础风险审核，可以进入模拟交易流程",
        "decision": decision,
        "max_risk": max_risk,
        "risk_amount": risk_amount,
        "risk_percent": round(actual_risk_percent, 6),
    }
