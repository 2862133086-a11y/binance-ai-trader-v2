
"""交易安全审核模块。

所有模拟开仓操作必须经过本模块审核。
本模块不执行下单。
"""

import math


MAX_RISK_PERCENT = 0.005
MAX_ALTCOIN_RISK_PERCENT = 0.0025


def _valid_number(value):
    """检查是否为有限数字，拒绝 bool。"""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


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
    if decision not in ("LONG", "SHORT", "HOLD"):
        return {
            "allowed": False,
            "reason": "交易信号无效",
        }

    if decision == "HOLD":
        return {
            "allowed": False,
            "reason": "当前信号为观望",
        }

    # 2. 检查持仓状态
    if not isinstance(current_position, bool):
        return {
            "allowed": False,
            "reason": "当前持仓状态无效",
        }

    if current_position:
        return {
            "allowed": False,
            "reason": "已有持仓，不允许同时开设新仓位",
        }

    # 3. 检查标记参数
    if not isinstance(is_altcoin, bool):
        return {
            "allowed": False,
            "reason": "山寨币标记无效",
        }

    if not isinstance(short_approved, bool):
        return {
            "allowed": False,
            "reason": "做空审核状态无效",
        }

    # 4. 检查价格、风险金额和账户余额
    values = [
        entry_price,
        stop_loss,
        risk_amount,
        account_balance,
    ]

    if not all(_valid_number(value) for value in values):
        return {
            "allowed": False,
            "reason": "交易参数缺失或包含无效数字",
        }

    if not all(value > 0 for value in values):
        return {
            "allowed": False,
            "reason": "交易参数必须大于零",
        }

    # 5. 检查止损方向
    if decision == "LONG" and stop_loss >= entry_price:
        return {
            "allowed": False,
            "reason": "做多止损必须低于入场价格",
        }

    if decision == "SHORT" and stop_loss <= entry_price:
        return {
            "allowed": False,
            "reason": "做空止损必须高于入场价格",
        }

    # 6. 检查单笔风险
    max_risk = account_balance * MAX_RISK_PERCENT

    if risk_amount > max_risk:
        return {
            "allowed": False,
            "reason": "单笔风险超过账户资金的0.5%",
        }

    # 7. 山寨币额外风险限制
    if is_altcoin:
        altcoin_max_risk = (
            account_balance * MAX_ALTCOIN_RISK_PERCENT
        )

        if risk_amount > altcoin_max_risk:
            return {
                "allowed": False,
                "reason": "山寨币单笔风险超过账户资金的0.25%",
            }

    # 8. 做空专项审核
    if decision == "SHORT" and not short_approved:
        return {
            "allowed": False,
            "reason": "做空尚未通过专项审核",
        }

    # 9. 审核通过
    return {
        "allowed": True,
        "reason": "通过基础风险审核，可以进入模拟交易流程",
        "decision": decision,
        "max_risk": max_risk,
        "risk_amount": risk_amount,
        "risk_percent": round(
            risk_amount / account_balance,
            6,
        ),
    }
