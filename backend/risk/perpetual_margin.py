"""USDT 线性永续逐仓保证金与强平价研究模型。

本模块只计算调用方提供的保证金档位假设，不内置交易所参数，也不连接下单接口。
档位中的 maintenance_amount 按维护保证金公式：
维护保证金 = 名义价值 * maintenance_margin_rate - maintenance_amount。
"""
import math


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


def _reject(reason):
    return {"status": "rejected", "reason": reason}


def _validate_tiers(tiers):
    if not isinstance(tiers, (list, tuple)) or not tiers:
        return None, "必须提供非空保证金档位"
    parsed = []
    previous_cap = 0.0
    for index, tier in enumerate(tiers):
        if not isinstance(tier, dict):
            return None, "保证金档位格式无效"
        cap = tier.get("max_notional")
        imr = tier.get("initial_margin_rate")
        mmr = tier.get("maintenance_margin_rate")
        deduction = tier.get("maintenance_amount", 0.0)
        if cap is not None and not _finite(cap):
            return None, "档位名义金额上限必须是有限数字或最后一档的None"
        if not all(_finite(v) for v in (imr, mmr, deduction)):
            return None, "档位保证金参数包含无效数字"
        if (
            (cap is not None and cap <= previous_cap)
            or not 0 < imr <= 1
            or not 0 < mmr <= imr
            or deduction < 0
        ):
            return None, "档位上限、初始保证金率或维持保证金参数无效"
        if cap is None and index != len(tiers) - 1:
            return None, "只有最后一档允许max_notional为None"
        if mmr * previous_cap + 1e-10 < deduction:
            return None, "档位维护保证金扣减额超过档位起点维护保证金"
        if index > 0:
            previous = parsed[-1]
            previous_maintenance = (
                previous["maintenance_margin_rate"] * previous_cap
                - previous["maintenance_amount"]
            )
            current_maintenance = mmr * previous_cap - deduction
            if not math.isclose(
                previous_maintenance,
                current_maintenance,
                rel_tol=1e-8,
                abs_tol=1e-8,
            ):
                return None, "相邻保证金档位的维持保证金公式不连续"
        if cap is not None and mmr * cap + 1e-10 < deduction:
            return None, "档位维护保证金扣减额超过档位边界维护保证金"
        parsed.append({
            "max_notional": None if cap is None else float(cap),
            "initial_margin_rate": float(imr),
            "maintenance_margin_rate": float(mmr),
            "maintenance_amount": float(deduction),
        })
        if cap is not None:
            previous_cap = float(cap)
    if parsed[-1]["max_notional"] is not None:
        return None, "最后一档必须使用max_notional=None覆盖更高名义金额"
    return parsed, None


def calculate_isolated_liquidation(
    *,
    side,
    quantity,
    entry_price,
    mark_price,
    isolated_margin,
    tiers,
    liquidation_fee_rate=0.0,
    tier_source,
    as_of_ms,
):
    """估算线性USDT合约逐仓强平价；所有费率/档位均由调用方提供。

    isolated_margin 是分配给该仓位的逐仓保证金，不是整个账户余额。
    liquidation_fee_rate 作为强平触发所需的额外费用缓冲计入阈值。
    """
    if side not in ("long", "short"):
        return _reject("持仓方向必须是long或short")
    if not all(_finite(v) for v in (quantity, entry_price, mark_price, isolated_margin, liquidation_fee_rate)):
        return _reject("仓位或费用参数包含无效数字")
    if quantity <= 0 or entry_price <= 0 or mark_price <= 0 or isolated_margin <= 0:
        return _reject("数量、入场价格、标记价格和逐仓保证金必须大于零")
    if not 0 <= liquidation_fee_rate < 1:
        return _reject("强平费用率必须在0到1之间")
    if not isinstance(tier_source, str) or not tier_source.strip():
        return _reject("必须注明保证金档位来源")
    if isinstance(as_of_ms, bool) or not isinstance(as_of_ms, int) or as_of_ms <= 0:
        return _reject("档位生效时间戳无效")

    parsed, error = _validate_tiers(tiers)
    if error:
        return _reject(error)

    try:
        notional = float(quantity) * float(entry_price)
        if not math.isfinite(notional) or notional <= 0:
            return _reject("仓位名义金额计算溢出")
        entry_tier = next(
            tier for tier in parsed
            if tier["max_notional"] is None or notional <= tier["max_notional"]
        )
        initial_required = notional * entry_tier["initial_margin_rate"]
        current_notional = float(quantity) * float(mark_price)
        current_tier = next(
            tier for tier in parsed
            if tier["max_notional"] is None or current_notional <= tier["max_notional"]
        )
        maintenance = (
            current_notional * current_tier["maintenance_margin_rate"]
            - current_tier["maintenance_amount"]
        )
        fee_buffer = current_notional * float(liquidation_fee_rate)
        unrealized_pnl = (
            (float(mark_price) - float(entry_price)) * float(quantity)
            if side == "long"
            else (float(entry_price) - float(mark_price)) * float(quantity)
        )
        current_equity = float(isolated_margin) + unrealized_pnl
        if not all(math.isfinite(v) for v in (
            initial_required, current_notional, maintenance,
            fee_buffer, unrealized_pnl, current_equity,
        )):
            return _reject("保证金金额计算溢出")
        if maintenance < 0:
            return _reject("当前标记价格对应档位的维护保证金计算为负数")
        if float(isolated_margin) + 1e-10 < initial_required:
            return _reject("逐仓保证金低于入场档位初始保证金要求")

        lower_cap = 0.0
        liquidation_price = None
        liquidation_tier = None
        for tier in parsed:
            mmr = tier["maintenance_margin_rate"]
            deduction = tier["maintenance_amount"]
            if side == "long":
                denominator = float(quantity) * (1 - mmr - liquidation_fee_rate)
                numerator = notional - float(isolated_margin) - deduction
            else:
                denominator = float(quantity) * (1 + mmr + liquidation_fee_rate)
                numerator = notional + float(isolated_margin) + deduction
            if denominator <= 0:
                return _reject("强平价公式分母无效")
            candidate = numerator / denominator
            candidate_notional = candidate * float(quantity)
            upper_cap = tier["max_notional"]
            in_tier = (
                candidate > 0
                and candidate_notional > lower_cap - 1e-8
                and (upper_cap is None or candidate_notional <= upper_cap + 1e-8)
            )
            if in_tier:
                liquidation_price = candidate
                liquidation_tier = tier
                break
            if upper_cap is not None:
                lower_cap = upper_cap

        if liquidation_price is None or not math.isfinite(liquidation_price):
            return _reject("无法在提供的保证金档位中求得有效强平价")
        if side == "long" and liquidation_price >= entry_price:
            return _reject("多仓强平价不低于入场价，逐仓缓冲不足")
        if side == "short" and liquidation_price <= entry_price:
            return _reject("空仓强平价不高于入场价，逐仓缓冲不足")

        distance = abs(entry_price - liquidation_price) / entry_price
        coverage_denominator = maintenance + fee_buffer
        current_maintenance_coverage = (
            current_equity / coverage_denominator
            if coverage_denominator > 0
            else None
        )
        return {
            "status": "success",
            "side": side,
            "notional_usdt": notional,
            "current_notional_usdt": current_notional,
            "current_mark_price": float(mark_price),
            "initial_margin_required_usdt": initial_required,
            "isolated_margin_allocated_usdt": float(isolated_margin),
            "current_unrealized_pnl_usdt": unrealized_pnl,
            "current_equity_usdt": current_equity,
            "maintenance_margin_estimate_usdt": maintenance,
            "liquidation_fee_buffer_usdt": fee_buffer,
            "liquidation_threshold_breached": current_equity <= maintenance + fee_buffer,
            "liquidation_price": liquidation_price,
            "liquidation_distance_percent": distance * 100,
            "maintenance_coverage_ratio": current_maintenance_coverage,
            "entry_tier": dict(entry_tier),
            "current_tier": dict(current_tier),
            "liquidation_tier": dict(liquidation_tier),
            "tier_source": tier_source.strip(),
            "tier_as_of_ms": as_of_ms,
            "inputs_are_external_assumptions": True,
            "warning": "研究估算：不含交易所动态档位更新、资金费变化、追加保证金、自动减仓、保险基金、价格标记差异及真实清算执行；不得作为实盘强平价或开仓许可。",
        }
    except (ArithmeticError, StopIteration, OverflowError, ValueError):
        return _reject("保证金或强平价格计算异常")
