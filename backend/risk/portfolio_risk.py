"""账户级组合风险预算：总敞口、单币集中度、相关性簇和止损风险。"""

from __future__ import annotations

import math
from dataclasses import dataclass


def _number(value, label, *, positive=False, nonnegative=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label}必须是有限数字")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{label}必须是有限数字") from None
    if not math.isfinite(result):
        raise ValueError(f"{label}必须是有限数字")
    if positive and result <= 0:
        raise ValueError(f"{label}必须大于0")
    if nonnegative and result < 0:
        raise ValueError(f"{label}不能为负数")
    return result


@dataclass(frozen=True)
class PortfolioRiskLimits:
    max_positions: int = 1
    max_gross_exposure_fraction: float = 0.20
    max_single_symbol_exposure_fraction: float = 0.20
    max_altcoin_exposure_fraction: float = 0.05
    max_portfolio_risk_fraction: float = 0.005
    max_altcoin_stop_risk_fraction: float = 0.0025
    max_correlated_exposure_fraction: float = 0.20
    correlation_threshold: float = 0.80

    def __post_init__(self):
        if (
            isinstance(self.max_positions, bool)
            or not isinstance(self.max_positions, int)
            or not 1 <= self.max_positions <= 100
        ):
            raise ValueError("max_positions必须在1到100之间")
        for name in (
            "max_gross_exposure_fraction",
            "max_single_symbol_exposure_fraction",
            "max_altcoin_exposure_fraction",
            "max_portfolio_risk_fraction",
            "max_altcoin_stop_risk_fraction",
            "max_correlated_exposure_fraction",
        ):
            value = _number(getattr(self, name), name, positive=True)
            if value > 1:
                raise ValueError(f"{name}不能超过100%")
        threshold = _number(
            self.correlation_threshold, "correlation_threshold",
            positive=True,
        )
        if threshold > 1:
            raise ValueError("correlation_threshold不能超过1")


class PortfolioRiskManager:
    """纯计算组合风险评估器，不会修改仓位或提交订单。"""

    def __init__(self, limits=None):
        self.limits = limits or PortfolioRiskLimits()
        if not isinstance(self.limits, PortfolioRiskLimits):
            raise ValueError("limits必须是PortfolioRiskLimits")

    @staticmethod
    def _normalize_position(position, index):
        if not isinstance(position, dict):
            raise ValueError(f"第{index + 1}个仓位必须是对象")
        symbol = position.get("symbol")
        side = position.get("side")
        if (
            not isinstance(symbol, str) or not symbol
            or symbol != symbol.strip().upper()
            or not symbol.isalnum() or len(symbol) > 30
        ):
            raise ValueError(f"第{index + 1}个仓位交易对无效")
        if side not in {"long", "short"}:
            raise ValueError(f"第{index + 1}个仓位方向无效")
        quantity = _number(position.get("quantity"), "quantity", positive=True)
        entry = _number(position.get("entry_price"), "entry_price", positive=True)
        stop = _number(position.get("stop_loss"), "stop_loss", positive=True)
        is_altcoin = position.get("is_altcoin")
        if not isinstance(is_altcoin, bool):
            raise ValueError(f"第{index + 1}个仓位is_altcoin必须是布尔值")
        short_approved = position.get("short_approved", False)
        if not isinstance(short_approved, bool):
            raise ValueError(f"第{index + 1}个仓位short_approved必须是布尔值")
        if side == "long" and stop >= entry:
            raise ValueError(f"第{index + 1}个多仓止损必须低于入场价")
        if side == "short" and stop <= entry:
            raise ValueError(f"第{index + 1}个空仓止损必须高于入场价")
        fees = _number(
            position.get("estimated_fees_usdt", 0),
            "estimated_fees_usdt", nonnegative=True,
        )
        slippage = _number(
            position.get("estimated_slippage_usdt", 0),
            "estimated_slippage_usdt", nonnegative=True,
        )
        notional = entry * quantity
        stop_risk = abs(entry - stop) * quantity + fees + slippage
        if not math.isfinite(notional) or not math.isfinite(stop_risk):
            raise ValueError(f"第{index + 1}个仓位名义敞口或止损风险溢出")
        return {
            "symbol": symbol,
            "side": side,
            "quantity": quantity,
            "entry_price": entry,
            "stop_loss": stop,
            "is_altcoin": is_altcoin,
            "short_approved": short_approved,
            "notional_usdt": notional,
            "planned_stop_risk_usdt": stop_risk,
        }

    @staticmethod
    def _correlation(correlations, first, second):
        if not isinstance(correlations, dict):
            return None
        value = None
        if isinstance(correlations.get(first), dict):
            value = correlations[first].get(second)
        if value is None and isinstance(correlations.get(second), dict):
            value = correlations[second].get(first)
        if value is None:
            return None
        result = _number(value, "correlation")
        if not -1 <= result <= 1:
            raise ValueError("相关系数必须在-1到1之间")
        return result

    def evaluate(self, positions, account_equity, *, correlations=None):
        if not isinstance(positions, list):
            raise ValueError("positions必须是列表")
        equity = _number(account_equity, "account_equity", positive=True)
        normalized = [
            self._normalize_position(position, index)
            for index, position in enumerate(positions)
        ]
        limits = self.limits
        breaches = []

        if len(normalized) > limits.max_positions:
            breaches.append("position_count_limit")

        gross = math.fsum(item["notional_usdt"] for item in normalized)
        stop_risk = math.fsum(
            item["planned_stop_risk_usdt"] for item in normalized
        )
        altcoin_exposure = math.fsum(
            item["notional_usdt"] for item in normalized if item["is_altcoin"]
        )
        if not all(math.isfinite(value) for value in (gross, stop_risk, altcoin_exposure)):
            raise ValueError("组合风险累计值溢出")

        gross_fraction = gross / equity
        risk_fraction = stop_risk / equity
        altcoin_fraction = altcoin_exposure / equity
        if gross_fraction > limits.max_gross_exposure_fraction:
            breaches.append("gross_exposure_limit")
        if risk_fraction > limits.max_portfolio_risk_fraction:
            breaches.append("portfolio_stop_risk_limit")
        for item in normalized:
            if (
                item["is_altcoin"]
                and item["planned_stop_risk_usdt"] / equity
                > limits.max_altcoin_stop_risk_fraction
            ):
                breaches.append(f"altcoin_stop_risk_limit:{item['symbol']}")
        if altcoin_fraction > limits.max_altcoin_exposure_fraction:
            breaches.append("altcoin_exposure_limit")

        by_symbol = {}
        for item in normalized:
            by_symbol[item["symbol"]] = (
                by_symbol.get(item["symbol"], 0.0) + item["notional_usdt"]
            )
            if item["side"] == "short" and not item["short_approved"]:
                breaches.append(f"short_not_approved:{item['symbol']}")
        for symbol, exposure in by_symbol.items():
            if exposure / equity > limits.max_single_symbol_exposure_fraction:
                breaches.append(f"single_symbol_concentration:{symbol}")

        parent = list(range(len(normalized)))

        def find(index):
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index

        def union(first, second):
            root_a = find(first)
            root_b = find(second)
            if root_a != root_b:
                parent[root_b] = root_a

        unknown_pairs = []
        for first in range(len(normalized)):
            for second in range(first + 1, len(normalized)):
                symbol_a = normalized[first]["symbol"]
                symbol_b = normalized[second]["symbol"]
                correlation = (
                    1.0 if symbol_a == symbol_b
                    else self._correlation(correlations, symbol_a, symbol_b)
                )
                if correlation is None:
                    unknown_pairs.append([symbol_a, symbol_b])
                elif correlation >= limits.correlation_threshold:
                    union(first, second)

        clusters = {}
        for index, item in enumerate(normalized):
            root = find(index)
            cluster = clusters.setdefault(root, {
                "symbols": [], "notional_usdt": 0.0,
            })
            if item["symbol"] not in cluster["symbols"]:
                cluster["symbols"].append(item["symbol"])
            cluster["notional_usdt"] += item["notional_usdt"]

        correlation_clusters = []
        for cluster in clusters.values():
            fraction = cluster["notional_usdt"] / equity
            cluster_result = {
                **cluster,
                "exposure_fraction": round(fraction, 8),
            }
            correlation_clusters.append(cluster_result)
            if (
                len(cluster["symbols"]) > 1
                and fraction > limits.max_correlated_exposure_fraction
            ):
                breaches.append(
                    "correlated_exposure_limit:"
                    + ",".join(sorted(cluster["symbols"]))
                )

        return {
            "status": "allowed" if not breaches else "blocked",
            "allowed": not breaches,
            "breaches": sorted(set(breaches)),
            "account_equity": equity,
            "metrics": {
                "position_count": len(normalized),
                "gross_exposure_usdt": round(gross, 8),
                "gross_exposure_fraction": round(gross_fraction, 8),
                "planned_stop_risk_usdt": round(stop_risk, 8),
                "planned_stop_risk_fraction": round(risk_fraction, 8),
                "altcoin_exposure_usdt": round(altcoin_exposure, 8),
                "altcoin_exposure_fraction": round(altcoin_fraction, 8),
                "single_symbol_exposure_usdt": by_symbol,
            },
            "correlation_clusters": correlation_clusters,
            "unknown_correlation_pairs": unknown_pairs,
            "positions": normalized,
            "limits": {
                "max_positions": limits.max_positions,
                "max_gross_exposure_fraction": limits.max_gross_exposure_fraction,
                "max_single_symbol_exposure_fraction": limits.max_single_symbol_exposure_fraction,
                "max_altcoin_exposure_fraction": limits.max_altcoin_exposure_fraction,
                "max_portfolio_risk_fraction": limits.max_portfolio_risk_fraction,
                "max_altcoin_stop_risk_fraction": limits.max_altcoin_stop_risk_fraction,
                "max_correlated_exposure_fraction": limits.max_correlated_exposure_fraction,
                "correlation_threshold": limits.correlation_threshold,
            },
            "order_submitted": False,
        }
