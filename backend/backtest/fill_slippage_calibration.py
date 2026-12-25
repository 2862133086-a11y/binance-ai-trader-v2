"""基于模拟委托回报的成交偏差分析（仅研究，不修改执行参数）。"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal, InvalidOperation
import math

MAX_SAMPLES = 100_000
MIN_TRAIN_SAMPLES = 20
MIN_VALIDATION_SAMPLES = 5


def _decimal(value, name, *, positive=False, nonnegative=False):
    if isinstance(value, bool):
        raise ValueError(f"{name} invalid")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{name} invalid") from None
    if not result.is_finite():
        raise ValueError(f"{name} must be finite")
    if positive and result <= 0:
        raise ValueError(f"{name} must be positive")
    if nonnegative and result < 0:
        raise ValueError(f"{name} must be non-negative")
    return result


def _quantile(values, q):
    ordered = sorted(values)
    if not ordered:
        return None
    index = (len(ordered) - 1) * q
    low = math.floor(index)
    high = math.ceil(index)
    if low == high:
        return round(ordered[low], 8)
    return round(ordered[low] + (ordered[high] - ordered[low]) * (index - low), 8)


def build_fill_slippage_calibration_report(samples):
    """用真实的 paper-fill 回报对比决策时到达中间价。

    BUY 的不利偏差=(成交价/到达中间价-1)，SELL 反向计算；
    费用单独计量并另给含费实现短缺。按时间排序后前70%训练、后30%验证。
    本报告不会自动改写撮合模型、滑点参数或策略阈值。
    """
    if not isinstance(samples, list) or not samples or len(samples) > MAX_SAMPLES:
        raise ValueError("samples must be a non-empty bounded list")
    groups = defaultdict(list)
    for i, row in enumerate(samples):
        if not isinstance(row, dict):
            raise ValueError(f"sample {i} must be an object")
        symbol = row.get("symbol")
        regime = row.get("regime")
        side = row.get("side")
        ts = row.get("timestamp_ms")
        if not isinstance(symbol, str) or not symbol.strip() or not symbol.isalnum():
            raise ValueError(f"sample {i} has invalid symbol")
        if not isinstance(regime, str) or not regime.strip() or len(regime) > 80:
            raise ValueError(f"sample {i} has invalid regime")
        if side not in ("BUY", "SELL"):
            raise ValueError(f"sample {i} has invalid side")
        if isinstance(ts, bool) or not isinstance(ts, int) or ts <= 0:
            raise ValueError(f"sample {i} has invalid timestamp")
        arrival = _decimal(row.get("arrival_mid_price"), "arrival_mid_price", positive=True)
        fill = _decimal(row.get("fill_price"), "fill_price", positive=True)
        qty = _decimal(row.get("filled_quantity"), "filled_quantity", positive=True)
        fee = _decimal(row.get("fee_quote"), "fee_quote", nonnegative=True)
        latency = row.get("latency_ms")
        if isinstance(latency, bool) or not isinstance(latency, int) or latency < 0:
            raise ValueError(f"sample {i} has invalid latency_ms")
        raw = (fill / arrival - 1) * Decimal(10_000)
        signed = raw if side == "BUY" else -raw
        notional = fill * qty
        fee_bps = fee / notional * Decimal(10_000)
        total = signed + fee_bps
        groups[(symbol.upper(), regime.strip(), side)].append({
            "timestamp_ms": ts,
            "slippage_bps": float(signed),
            "fee_bps": float(fee_bps),
            "implementation_shortfall_bps": float(total),
            "latency_ms": latency,
            "filled_quantity": float(qty),
            "notional_quote": float(notional),
        })

    reports = []
    for (symbol, regime, side), rows in sorted(groups.items()):
        rows.sort(key=lambda x: x["timestamp_ms"])
        if any(b["timestamp_ms"] <= a["timestamp_ms"] for a, b in zip(rows, rows[1:])):
            raise ValueError(f"timestamps must be unique and increasing within {symbol}/{regime}/{side}")
        split = int(len(rows) * 0.7)
        train, validation = rows[:split], rows[split:]
        ready = len(train) >= MIN_TRAIN_SAMPLES and len(validation) >= MIN_VALIDATION_SAMPLES
        baseline = _quantile([x["implementation_shortfall_bps"] for x in train], 0.5) if train else None
        val_errors = [abs(x["implementation_shortfall_bps"] - baseline) for x in validation] if ready else []
        reports.append({
            "symbol": symbol, "regime": regime, "side": side,
            "sample_count": len(rows), "train_count": len(train),
            "validation_count": len(validation),
            "calibration_evidence_sufficient": ready,
            "training_median_slippage_bps": _quantile([x["slippage_bps"] for x in train], 0.5),
            "training_median_fee_bps": _quantile([x["fee_bps"] for x in train], 0.5),
            "training_median_implementation_shortfall_bps": baseline,
            "validation_median_implementation_shortfall_bps": _quantile([x["implementation_shortfall_bps"] for x in validation], 0.5),
            "validation_p95_implementation_shortfall_bps": _quantile([x["implementation_shortfall_bps"] for x in validation], 0.95),
            "validation_median_absolute_error_bps": _quantile(val_errors, 0.5) if val_errors else None,
            "validation_p95_absolute_error_bps": _quantile(val_errors, 0.95) if val_errors else None,
            "validation_median_latency_ms": _quantile([float(x["latency_ms"]) for x in validation], 0.5),
            "validation_total_notional_quote": round(sum(x["notional_quote"] for x in validation), 8),
        })
    return {
        "status": "success",
        "mode": "paper_fill_slippage_calibration_research",
        "group_count": len(reports), "sample_count": len(samples),
        "groups": reports,
        "parameter_updates_applied": False,
        "execution_enabled": False,
        "trading_authorized": False,
        "warning": "仅接受有到达中间价与模拟成交回报配对的数据；结果是分组历史统计，不证明未来成交成本。样本不足、分布漂移或验证误差恶化时不得自动下调滑点假设。不得将公开aggTrade推断出的估算成交冒充paper-fill回报。",
    }
