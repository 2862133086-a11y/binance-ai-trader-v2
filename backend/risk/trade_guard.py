"""交易安全审核模块。"""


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
    """
    开仓前的最后风险审核。

    decision: LONG / SHORT / HOLD
    current_position: 当前持仓，有仓位传 True，无仓位传 False
    entry_price: 计划入场价格
    stop_loss: 止损价格
    risk_amount: 预计止损亏损金额
    account_balance: 账户余额
    is_altcoin: 是否为山寨币
    short_approved: 是否通过做空专项审核
    """

    if decision not in ("LONG", "SHORT", "HOLD"):
        return {"allowed": False, "reason": "交易信号无效"}

    if decision == "HOLD":
        return {"allowed": False, "reason": "当前信号为观望"}

    if current_position:
        return {"allowed": False, "reason": "已有持仓，不允许同时开设新仓位"}

    values = [entry_price, stop_loss, risk_amount, account_balance]

    if not all(isinstance(v, (int, float)) for v in values):
        return {"allowed": False, "reason": "交易参数必须为数字"}

    if not all(v > 0 for v in values):
        return {"allowed": False, "reason": "交易参数必须大于 0"}

    # 检查止损方向
    if decision == "LONG" and stop_loss >= entry_price:
        return {"allowed": False, "reason": "做多止损必须低于入场价格"}

    if decision == "SHORT" and stop_loss <= entry_price:
        return {"allowed": False, "reason": "做空止损必须高于入场价格"}

    # 单笔风险不得超过账户余额的 0.5%
    max_risk = account_balance * 0.005

    if risk_amount > max_risk:
        return {"allowed": False, "reason": "单笔风险超过账户限制"}

    # 山寨币额外审核
    if is_altcoin and risk_amount > account_balance * 0.0025:
        return {"allowed": False, "reason": "山寨币单笔风险超过限制"}

    # 做空必须通过专项审核
    if decision == "SHORT" and not short_approved:
        return {"allowed": False, "reason": "做空尚未通过专项审核"}

    return {
        "allowed": True,
        "reason": "通过基础风险审核，可以进入模拟交易流程",
    }
