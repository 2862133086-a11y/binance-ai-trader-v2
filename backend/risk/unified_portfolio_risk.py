"""Unified crypto/equity portfolio risk gate using one reporting-currency basis.

Inputs must already be converted to the portfolio reporting currency using a
fresh, auditable FX mark. This module is a pure paper-risk evaluator: it never
submits orders and does not implement broker margin or liquidation mechanics.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


def _number(value, field, *, positive=False, nonnegative=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a finite number")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{field} must be a finite number") from None
    if not math.isfinite(result):
        raise ValueError(f"{field} must be a finite number")
    if positive and result <= 0:
        raise ValueError(f"{field} must be greater than zero")
    if nonnegative and result < 0:
        raise ValueError(f"{field} cannot be negative")
    return result


@dataclass(frozen=True)
class UnifiedPortfolioRiskLimits:
    max_positions: int = 1
    max_total_gross_exposure_fraction: float = 3.0
    max_crypto_gross_exposure_fraction: float = 3.0
    max_equity_gross_exposure_fraction: float = 3.0
    max_total_stop_risk_fraction: float = 0.005
    max_crypto_stop_risk_fraction: float = 0.005
    max_equity_stop_risk_fraction: float = 0.005
    max_altcoin_exposure_fraction: float = 0.65
    max_altcoin_stop_risk_fraction: float = 0.0025
    # Crypto remains capped at 3x; listed US equity perpetuals may use up to
    # 5x only after every margin, gap-stress, liquidity and coverage gate passes.
    # The shared portfolio gross-exposure ceiling remains independently enforced.
    max_crypto_leverage: float = 3.0
    max_equity_leverage: float = 3.0
    max_equity_perp_leverage: float = 5.0

    def __post_init__(self):
        if isinstance(self.max_positions, bool) or not isinstance(self.max_positions, int) or not 1 <= self.max_positions <= 100:
            raise ValueError("max_positions must be between 1 and 100")
        for field in (
            "max_total_gross_exposure_fraction",
            "max_crypto_gross_exposure_fraction",
            "max_equity_gross_exposure_fraction",
            "max_total_stop_risk_fraction",
            "max_crypto_stop_risk_fraction",
            "max_equity_stop_risk_fraction",
            "max_altcoin_exposure_fraction",
            "max_altcoin_stop_risk_fraction",
        ):
            value = _number(getattr(self, field), field, positive=True)
            ceiling = 3.0 if field in {
                "max_total_gross_exposure_fraction",
                "max_crypto_gross_exposure_fraction",
                "max_equity_gross_exposure_fraction",
            } else 1.0
            if value > ceiling:
                raise ValueError(f"{field} cannot exceed {ceiling}")
        crypto_cap = _number(self.max_crypto_leverage, "max_crypto_leverage", positive=True)
        if crypto_cap < 1 or crypto_cap > 3:
            raise ValueError("max_crypto_leverage must be between 1x and 3x")
        equity_cap = _number(self.max_equity_leverage, "max_equity_leverage", positive=True)
        if equity_cap < 1 or equity_cap > 3:
            raise ValueError("max_equity_leverage must be between 1x and 3x")
        equity_perp_cap = _number(
            self.max_equity_perp_leverage, "max_equity_perp_leverage", positive=True
        )
        if equity_perp_cap < 1 or equity_perp_cap > 5:
            raise ValueError("max_equity_perp_leverage must be between 1x and 5x")



class UnifiedPortfolioRiskManager:
    """Aggregate crypto and equity exposure under one account risk budget."""

    def __init__(self, limits=None):
        self.limits = limits or UnifiedPortfolioRiskLimits()
        if not isinstance(self.limits, UnifiedPortfolioRiskLimits):
            raise ValueError("limits must be UnifiedPortfolioRiskLimits")

    @staticmethod
    def _position(position, index):
        if not isinstance(position, dict):
            raise ValueError(f"position {index + 1} must be an object")
        asset_class = position.get("asset_class")
        if asset_class not in {"crypto", "us_equity", "us_equity_perp"}:
            raise ValueError(f"position {index + 1} asset_class is invalid")
        symbol = position.get("symbol")
        if not isinstance(symbol, str) or not symbol or symbol != symbol.strip().upper() or not symbol.isalnum() or len(symbol) > 30:
            raise ValueError(f"position {index + 1} symbol is invalid")
        side = position.get("side")
        if side not in {"long", "short"}:
            raise ValueError(f"position {index + 1} side is invalid")
        quote_currency = position.get("quote_currency")
        if not isinstance(quote_currency, str) or not quote_currency or quote_currency != quote_currency.strip().upper():
            raise ValueError(f"position {index + 1} quote_currency is invalid")
        fx_rate_fresh = position.get("fx_rate_fresh")
        if not isinstance(fx_rate_fresh, bool):
            raise ValueError(f"position {index + 1} fx_rate_fresh must be boolean")
        notional = _number(position.get("notional_base"), "notional_base", positive=True)
        margin = _number(position.get("margin_required_base"), "margin_required_base", positive=True)
        stop_risk = _number(position.get("stop_risk_base"), "stop_risk_base", positive=True)
        gap_risk = _number(position.get("gap_stress_loss_base", 0), "gap_stress_loss_base", nonnegative=True)
        is_altcoin = position.get("is_altcoin", False)
        short_approved = position.get("short_approved", False)
        for field, value in (("is_altcoin", is_altcoin), ("short_approved", short_approved)):
            if not isinstance(value, bool):
                raise ValueError(f"position {index + 1} {field} must be boolean")
        margin_model_ready = position.get("margin_model_ready", False)
        gap_stress_tested = position.get("gap_stress_tested", False)
        liquidity_ok = position.get("liquidity_ok", False)
        margin_coverage_ok = position.get("margin_coverage_ok", False)
        for field, value in (
            ("margin_model_ready", margin_model_ready),
            ("gap_stress_tested", gap_stress_tested),
            ("liquidity_ok", liquidity_ok),
            ("margin_coverage_ok", margin_coverage_ok),
        ):
            if not isinstance(value, bool):
                raise ValueError(f"position {index + 1} {field} must be boolean")
        leverage = notional / margin
        if not math.isfinite(leverage):
            raise ValueError(f"position {index + 1} leverage is invalid")
        return {
            "asset_class": asset_class, "symbol": symbol, "side": side,
            "quote_currency": quote_currency, "notional_base": notional,
            "margin_required_base": margin, "leverage": leverage,
            "stop_risk_base": stop_risk, "gap_stress_loss_base": gap_risk,
            "total_stressed_stop_risk_base": stop_risk + gap_risk,
            "is_altcoin": is_altcoin, "short_approved": short_approved,
            "fx_rate_fresh": fx_rate_fresh, "margin_model_ready": margin_model_ready,
            "gap_stress_tested": gap_stress_tested, "liquidity_ok": liquidity_ok,
            "margin_coverage_ok": margin_coverage_ok,
        }

    def evaluate(self, positions, account_equity, *, available_buying_power_base):
        if not isinstance(positions, list):
            raise ValueError("positions must be a list")
        equity = _number(account_equity, "account_equity", positive=True)
        buying_power = _number(
            available_buying_power_base, "available_buying_power_base",
            nonnegative=True,
        )
        normalized = [self._position(item, index) for index, item in enumerate(positions)]
        limits = self.limits
        breaches = []
        if len(normalized) > limits.max_positions:
            breaches.append("position_count_limit")
        equity_classes = {"us_equity", "us_equity_perp"}
        has_equity = any(item["asset_class"] in equity_classes for item in normalized)
        has_altcoin = any(item["asset_class"] == "crypto" and item["is_altcoin"] for item in normalized)
        if has_equity and has_altcoin:
            breaches.append("equity_altcoin_mutual_exclusion")
        total_gross = math.fsum(item["notional_base"] for item in normalized)
        total_margin = math.fsum(item["margin_required_base"] for item in normalized)
        total_risk = math.fsum(item["total_stressed_stop_risk_base"] for item in normalized)
        crypto_gross = math.fsum(item["notional_base"] for item in normalized if item["asset_class"] == "crypto")
        equity_gross = math.fsum(item["notional_base"] for item in normalized if item["asset_class"] in equity_classes)
        crypto_risk = math.fsum(item["total_stressed_stop_risk_base"] for item in normalized if item["asset_class"] == "crypto")
        equity_risk = math.fsum(item["total_stressed_stop_risk_base"] for item in normalized if item["asset_class"] in equity_classes)
        altcoin_gross = math.fsum(item["notional_base"] for item in normalized if item["asset_class"] == "crypto" and item["is_altcoin"])
        altcoin_risk = math.fsum(item["total_stressed_stop_risk_base"] for item in normalized if item["asset_class"] == "crypto" and item["is_altcoin"])
        if not all(math.isfinite(value) for value in (total_gross, total_margin, total_risk, crypto_gross, equity_gross, crypto_risk, equity_risk, altcoin_gross, altcoin_risk)):
            raise ValueError("portfolio risk aggregation overflowed")
        if total_margin > buying_power:
            breaches.append("insufficient_buying_power")
        if total_gross / equity > limits.max_total_gross_exposure_fraction:
            breaches.append("total_gross_exposure_limit")
        if crypto_gross / equity > limits.max_crypto_gross_exposure_fraction:
            breaches.append("crypto_gross_exposure_limit")
        if equity_gross / equity > limits.max_equity_gross_exposure_fraction:
            breaches.append("equity_gross_exposure_limit")
        if total_risk / equity > limits.max_total_stop_risk_fraction:
            breaches.append("total_stop_risk_limit")
        if crypto_risk / equity > limits.max_crypto_stop_risk_fraction:
            breaches.append("crypto_stop_risk_limit")
        if equity_risk / equity > limits.max_equity_stop_risk_fraction:
            breaches.append("equity_stop_risk_limit")
        if altcoin_gross / equity > limits.max_altcoin_exposure_fraction:
            breaches.append("altcoin_exposure_limit")
        if altcoin_risk / equity > limits.max_altcoin_stop_risk_fraction:
            breaches.append("altcoin_stop_risk_limit")
        for item in normalized:
            label = f"{item['asset_class']}:{item['symbol']}"
            if not item["fx_rate_fresh"]:
                breaches.append(f"stale_or_missing_fx:{label}")
            if item["side"] == "short" and not item["short_approved"]:
                breaches.append(f"short_not_approved:{label}")
            if item["asset_class"] == "crypto" and item["side"] == "short":
                breaches.append(f"crypto_directional_short_disabled:{label}")
            if item["leverage"] > 1:
                if item["asset_class"] == "crypto" and item["is_altcoin"]:
                    breaches.append(f"altcoin_leverage_disabled:{label}")
                else:
                    if item["asset_class"] == "crypto":
                        cap = limits.max_crypto_leverage
                        asset_label = "crypto"
                    elif item["asset_class"] == "us_equity_perp":
                        cap = limits.max_equity_perp_leverage
                        asset_label = "equity_perp"
                    else:
                        cap = limits.max_equity_leverage
                        asset_label = "equity"
                    if item["leverage"] > cap:
                        breaches.append(
                            f"human_approval_required:{asset_label}_leverage_exceeds_configured_cap:{label}"
                        )
                        breaches.append(f"{asset_label}_leverage_limit:{label}")
                    elif not all((
                        item["margin_model_ready"], item["gap_stress_tested"],
                        item["liquidity_ok"], item["margin_coverage_ok"],
                    )):
                        breaches.append(f"{asset_label}_leverage_gates_incomplete:{label}")
        unique_breaches = sorted(set(breaches))
        human_notification_required = any(
            item.startswith("human_approval_required:") for item in unique_breaches
        )
        return {
            "status": "allowed" if not unique_breaches else "blocked",
            "allowed": not unique_breaches,
            "breaches": unique_breaches,
            "human_notification_required": human_notification_required,
            "human_approval_required": human_notification_required,
            "account_equity": equity,
            "metrics": {
                "available_buying_power_base": buying_power,
                "required_margin_base": total_margin,
                "total_gross_exposure_base": total_gross,
                "total_gross_exposure_fraction": total_gross / equity,
                "crypto_gross_exposure_base": crypto_gross,
                "equity_gross_exposure_base": equity_gross,
                "total_stressed_stop_risk_base": total_risk,
                "total_stressed_stop_risk_fraction": total_risk / equity,
                "crypto_stressed_stop_risk_base": crypto_risk,
                "equity_stressed_stop_risk_base": equity_risk,
                "altcoin_exposure_base": altcoin_gross,
                "altcoin_stressed_stop_risk_base": altcoin_risk,
            },
            "positions": normalized,
            "limits": {
                "max_positions": limits.max_positions,
                "max_total_gross_exposure_fraction": limits.max_total_gross_exposure_fraction,
                "max_crypto_gross_exposure_fraction": limits.max_crypto_gross_exposure_fraction,
                "max_equity_gross_exposure_fraction": limits.max_equity_gross_exposure_fraction,
                "max_total_stop_risk_fraction": limits.max_total_stop_risk_fraction,
                "max_crypto_stop_risk_fraction": limits.max_crypto_stop_risk_fraction,
                "max_equity_stop_risk_fraction": limits.max_equity_stop_risk_fraction,
                "max_crypto_leverage": limits.max_crypto_leverage,
                "max_equity_leverage": limits.max_equity_leverage,
                "max_equity_perp_leverage": limits.max_equity_perp_leverage,
            },
            "order_submitted": False,
            "paper_only": True,
        }
