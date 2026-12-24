"""资金费率套利双腿保证金需求估算。

所有保证金率必须由调用方提供并注明来源；本模块不猜测交易所分档规则，
也不计算真实强平价格。
"""
import math


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


def estimate_funding_arbitrage_margin(
    position,
    *,
    spot_price,
    perpetual_price,
    account_equity_usdt,
    spot_collateral_rate,
    perpetual_initial_margin_rate,
    perpetual_maintenance_margin_rate,
    additional_buffer_rate=0.10,
    minimum_maintenance_coverage=1.5,
):
    """使用外部给定的现货抵押率及合约保证金率估算资金占用。"""
    if not isinstance(position, dict):
        return {"status": "rejected", "reason": "套利持仓格式无效"}
    if position.get("spot_side") not in {"long", "short"} or position.get(
        "perpetual_side"
    ) not in {"long", "short"}:
        return {"status": "rejected", "reason": "套利双腿方向无效"}
    if position["spot_side"] == position["perpetual_side"]:
        return {"status": "rejected", "reason": "双腿方向相同，不能作为对冲套利估算"}
    spot_quantity = position.get("spot_quantity")
    perpetual_quantity = position.get("perpetual_quantity")
    numeric = {
        "spot_price": spot_price,
        "perpetual_price": perpetual_price,
        "account_equity_usdt": account_equity_usdt,
        "spot_quantity": spot_quantity,
        "perpetual_quantity": perpetual_quantity,
        "spot_collateral_rate": spot_collateral_rate,
        "perpetual_initial_margin_rate": perpetual_initial_margin_rate,
        "perpetual_maintenance_margin_rate": perpetual_maintenance_margin_rate,
        "additional_buffer_rate": additional_buffer_rate,
        "minimum_maintenance_coverage": minimum_maintenance_coverage,
    }
    if not all(_finite(value) for value in numeric.values()):
        return {"status": "rejected", "reason": "保证金估算参数包含无效数字"}
    if any(
        value <= 0
        for value in (
            spot_price,
            perpetual_price,
            account_equity_usdt,
            spot_quantity,
            perpetual_quantity,
            spot_collateral_rate,
            perpetual_initial_margin_rate,
            minimum_maintenance_coverage,
        )
    ):
        return {"status": "rejected", "reason": "价格、数量、权益、抵押率和覆盖倍数必须为正数"}
    if not 0 < perpetual_maintenance_margin_rate <= 1:
        return {"status": "rejected", "reason": "永续维持保证金率必须大于0且不超过1"}
    if not 0 <= additional_buffer_rate <= 1:
        return {"status": "rejected", "reason": "额外保证金缓冲率必须在0到1之间"}
    if (
        perpetual_initial_margin_rate > 1
        or perpetual_maintenance_margin_rate > perpetual_initial_margin_rate
        or spot_collateral_rate > 5
        or minimum_maintenance_coverage > 100
    ):
        return {"status": "rejected", "reason": "保证金率或覆盖倍数超出允许范围"}

    spot_notional = float(spot_quantity) * float(spot_price)
    perpetual_notional = float(perpetual_quantity) * float(perpetual_price)
    if not math.isfinite(spot_notional + perpetual_notional):
        return {"status": "rejected", "reason": "双腿名义金额计算溢出"}
    spot_collateral = spot_notional * float(spot_collateral_rate)
    perpetual_initial_margin = (
        perpetual_notional * float(perpetual_initial_margin_rate)
    )
    maintenance_margin = (
        perpetual_notional * float(perpetual_maintenance_margin_rate)
    )
    additional_buffer = (
        spot_notional + perpetual_notional
    ) * float(additional_buffer_rate)
    required_equity = (
        spot_collateral + perpetual_initial_margin + additional_buffer
    )
    if not all(
        math.isfinite(value)
        for value in (
            spot_collateral,
            perpetual_initial_margin,
            maintenance_margin,
            additional_buffer,
            required_equity,
        )
    ):
        return {"status": "rejected", "reason": "保证金需求计算溢出"}
    free_equity = float(account_equity_usdt) - required_equity
    coverage = float(account_equity_usdt) / maintenance_margin
    if not math.isfinite(free_equity) or not math.isfinite(coverage):
        return {"status": "rejected", "reason": "保证金权益或覆盖倍数计算溢出"}
    if free_equity < 0:
        decision = "INSUFFICIENT_INITIAL_MARGIN"
    elif coverage < minimum_maintenance_coverage:
        decision = "MAINTENANCE_BUFFER_LOW"
    else:
        decision = "MARGIN_OK"
    return {
        "status": "success",
        "decision": decision,
        "spot_notional_usdt": spot_notional,
        "perpetual_notional_usdt": perpetual_notional,
        "spot_collateral_required_usdt": spot_collateral,
        "perpetual_initial_margin_required_usdt": perpetual_initial_margin,
        "maintenance_margin_estimate_usdt": maintenance_margin,
        "additional_buffer_usdt": additional_buffer,
        "total_required_equity_usdt": required_equity,
        "account_equity_usdt": float(account_equity_usdt),
        "free_equity_after_requirements_usdt": free_equity,
        "maintenance_coverage_ratio": coverage,
        "inputs_are_external_assumptions": True,
        "warning": "估算不包含交易所分档维持保证金、逐仓/全仓抵押品折扣、资金费实时变化、强平手续费或真实清算价格；不可替代交易所保证金接口。",
    }
