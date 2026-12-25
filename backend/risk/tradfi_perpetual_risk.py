"""Conservative TradFi perpetual paper-risk model with explicit source-stamped inputs.

No Binance tier, fee, funding or account eligibility values are invented here.
The caller must provide current contract/account-specific inputs and provenance.
"""
from __future__ import annotations

import math

from backend.risk.perpetual_margin import calculate_isolated_liquidation


def _finite(value, field, *, positive=False, nonnegative=False):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"{field} must be a finite number")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{field} must be a finite number") from None
    if not math.isfinite(result):
        raise ValueError(f"{field} must be a finite number")
    if positive and result <= 0:
        raise ValueError(f"{field} must be positive")
    if nonnegative and result < 0:
        raise ValueError(f"{field} cannot be negative")
    return result


def evaluate_tradfi_position_risk(
    *, symbol: str, side: str, quantity: float, entry_price: float,
    mark_price: float, isolated_margin: float, margin_tiers: list,
    taker_fee_rate: float, funding_rate: float, funding_periods: int,
    adverse_gap_fraction: float, exit_slippage_fraction: float,
    funding_events: list | None = None,
    liquidation_fee_rate: float, settlement_currency: str,
    margin_tier_source: str, fee_source: str, funding_source: str,
    inputs_as_of_ms: int,
) -> dict:
    """Estimate fee/funding/margin/liquidation and adverse gap loss for paper review."""
    try:
        if not isinstance(symbol, str) or not symbol or symbol != symbol.strip().upper():
            raise ValueError("symbol is invalid")
        if side not in {"long", "short"}:
            raise ValueError("side must be long or short")
        if not isinstance(settlement_currency, str) or not settlement_currency.isalnum() or settlement_currency != settlement_currency.upper():
            raise ValueError("settlement_currency is invalid")
        for field, source in (
            ("margin_tier_source", margin_tier_source),
            ("fee_source", fee_source),
            ("funding_source", funding_source),
        ):
            if not isinstance(source, str) or not source.strip():
                raise ValueError(f"{field} is required")
        if isinstance(inputs_as_of_ms, bool) or not isinstance(inputs_as_of_ms, int) or inputs_as_of_ms <= 0:
            raise ValueError("inputs_as_of_ms is invalid")
        if isinstance(funding_periods, bool) or not isinstance(funding_periods, int) or not 0 <= funding_periods <= 100:
            raise ValueError("funding_periods must be between 0 and 100")
        qty = _finite(quantity, "quantity", positive=True)
        entry = _finite(entry_price, "entry_price", positive=True)
        mark = _finite(mark_price, "mark_price", positive=True)
        margin = _finite(isolated_margin, "isolated_margin", positive=True)
        fee_rate = _finite(taker_fee_rate, "taker_fee_rate", nonnegative=True)
        funding = _finite(funding_rate, "funding_rate")
        if abs(funding) > 1:
            raise ValueError("funding_rate magnitude cannot exceed 100% per interval")
        gap = _finite(adverse_gap_fraction, "adverse_gap_fraction", nonnegative=True)
        slip = _finite(exit_slippage_fraction, "exit_slippage_fraction", nonnegative=True)
        liq_fee = _finite(liquidation_fee_rate, "liquidation_fee_rate", nonnegative=True)
        if fee_rate >= 0.1 or gap > 0.9 or slip > 0.2 or liq_fee >= 0.1:
            raise ValueError("fee, gap, slippage or liquidation fee assumption is outside conservative bounds")
        notional_entry = qty * entry
        current_notional = qty * mark
        entry_fee = notional_entry * fee_rate
        stressed_exit_notional = current_notional * (1 + gap)
        exit_fee_reserve = stressed_exit_notional * fee_rate
        slippage_reserve = stressed_exit_notional * slip
        funding_event_count = 0
        funding_type_counts = {"Regular": 0, "Special": 0}
        if funding_events is None:
            funding_cash_flow = (
                -1.0 if side == "long" else 1.0
            ) * current_notional * funding * funding_periods
            funding_method = "source_stamped_rate_projection"
        else:
            if not isinstance(funding_events, list):
                raise ValueError("funding_events must be a list")
            funding_cash_flow = 0.0
            previous_funding_time = 0
            for event in funding_events:
                if not isinstance(event, dict) or event.get("symbol") != symbol:
                    raise ValueError("funding event symbol or payload is invalid")
                rate = _finite(event.get("fundingRate"), "funding event fundingRate")
                event_mark = _finite(event.get("markPrice"), "funding event markPrice", positive=True)
                event_time = event.get("fundingTime")
                if (
                    isinstance(event_time, bool) or not isinstance(event_time, int)
                    or event_time <= previous_funding_time
                ):
                    raise ValueError("funding event times must be strictly increasing")
                rate_type = event.get("rateType", "Regular")
                if rate_type not in funding_type_counts:
                    raise ValueError("funding event rateType is unknown")
                if abs(rate) > 1:
                    raise ValueError("funding event rate magnitude cannot exceed 100%")
                previous_funding_time = event_time
                funding_type_counts[rate_type] += 1
                funding_event_count += 1
                funding_cash_flow += (
                    (-1.0 if side == "long" else 1.0)
                    * qty * event_mark * rate
                )
            funding_method = "official_funding_rate_history_events"
        funding_debit_reserve = max(0.0, -funding_cash_flow)
        unrealized = (mark - entry) * qty if side == "long" else (entry - mark) * qty
        gap_loss = current_notional * gap
        stressed_equity = (
            margin + unrealized - entry_fee - exit_fee_reserve
            - slippage_reserve - funding_debit_reserve - gap_loss
        )
        maintenance_tier = next(
            (tier for tier in margin_tiers
             if tier.get("max_notional") is None or current_notional <= float(tier["max_notional"])),
            None,
        )
        if maintenance_tier is None:
            raise ValueError("no maintenance-margin tier covers the current notional")
        maintenance_margin = (
            current_notional * float(maintenance_tier["maintenance_margin_rate"])
            - float(maintenance_tier.get("maintenance_amount", 0.0))
        )
        effective_margin_for_liquidation = (
            margin - entry_fee - funding_debit_reserve - exit_fee_reserve - slippage_reserve
        )
        if effective_margin_for_liquidation <= 0:
            liquidation = {
                "status": "rejected",
                "reason": "fees_and_funding_consume_margin_before_liquidation_buffer",
            }
        else:
            liquidation = calculate_isolated_liquidation(
                side=side, quantity=qty, entry_price=entry, mark_price=mark,
                isolated_margin=effective_margin_for_liquidation,
                tiers=margin_tiers, liquidation_fee_rate=liq_fee,
                tier_source=margin_tier_source, as_of_ms=inputs_as_of_ms,
            )
        if not all(math.isfinite(value) for value in (
            notional_entry, current_notional, entry_fee, exit_fee_reserve,
            slippage_reserve, funding_cash_flow, stressed_equity, maintenance_margin,
        )):
            raise ValueError("risk calculation overflowed")
        coverage = stressed_equity / maintenance_margin if maintenance_margin > 0 else None
        breaches = []
        if stressed_equity <= maintenance_margin:
            breaches.append("stressed_equity_below_maintenance_margin")
        if effective_margin_for_liquidation <= 0:
            breaches.append("fees_and_funding_consume_margin")
        if liquidation.get("status") != "success":
            breaches.append("liquidation_model_unavailable_or_rejected")
        return {
            "status": "success", "allowed": False,
            "symbol": symbol, "side": side,
            "settlement_currency": settlement_currency,
            "notional_entry": notional_entry,
            "current_notional": current_notional,
            "entry_taker_fee_reserve": entry_fee,
            "exit_taker_fee_reserve": exit_fee_reserve,
            "exit_slippage_reserve": slippage_reserve,
            "funding_cash_flow_estimate": funding_cash_flow,
            "funding_debit_reserve": funding_debit_reserve,
            "funding_method": funding_method,
            "funding_event_count": funding_event_count,
            "funding_rate_type_counts": funding_type_counts,
            "unrealized_pnl": unrealized,
            "adverse_gap_loss": gap_loss,
            "stressed_equity_after_costs": stressed_equity,
            "maintenance_margin_estimate": maintenance_margin,
            "stressed_maintenance_coverage": coverage,
            "liquidation_estimate": liquidation,
            "breaches": breaches,
            "margin_tier_source": margin_tier_source,
            "fee_source": fee_source,
            "funding_source": funding_source,
            "inputs_as_of_ms": inputs_as_of_ms,
            "inputs_are_external_assumptions": True,
            "automatic_trading_allowed": False,
            "paper_only": True,
            "warning": (
                "Research-only isolated-margin estimate. Does not model Binance cross-margin "
                "accounting, tier changes, funding caps, insurance fund, ADL, liquidation queue, "
                "market halts, price-index methodology or real execution. Never grants entry permission."
            ),
        }
    except (ValueError, TypeError, ArithmeticError, AttributeError, OverflowError) as error:
        return {
            "status": "rejected", "allowed": False, "reason": str(error),
            "automatic_trading_allowed": False, "paper_only": True,
        }
