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


def normalize_funding_info(payload, *, symbol: str, observed_at_ms: int) -> dict:
    """Validate the public /fapi/v1/fundingInfo record for one exact contract."""
    try:
        if isinstance(observed_at_ms, bool) or not isinstance(observed_at_ms, int) or observed_at_ms <= 0:
            raise ValueError("observed_at_ms is invalid")
        records = payload if isinstance(payload, list) else [payload]
        matches = [
            item for item in records
            if isinstance(item, dict) and item.get("symbol") == symbol
        ]
        if len(matches) != 1:
            raise ValueError("fundingInfo must contain exactly one matching symbol")
        record = matches[0]
        cap = _finite(record.get("adjustedFundingRateCap"), "adjustedFundingRateCap", positive=True)
        floor = _finite(record.get("adjustedFundingRateFloor"), "adjustedFundingRateFloor")
        interval = record.get("fundingIntervalHours")
        if (
            floor >= 0 or floor < -0.02 or cap > 0.02
            or isinstance(interval, bool) or not isinstance(interval, int)
            or interval not in {4, 8}
        ):
            raise ValueError("fundingInfo cap, floor or interval is invalid")
        return {
            "status": "success",
            "symbol": symbol,
            "funding_rate_cap": cap,
            "funding_rate_floor": floor,
            "funding_interval_hours": interval,
            "source": "binance_public_funding_info",
            "observed_at_ms": observed_at_ms,
            "automatic_trading_allowed": False,
            "paper_only": True,
        }
    except (ValueError, TypeError, ArithmeticError, AttributeError, OverflowError) as error:
        return {
            "status": "rejected", "allowed": False, "reason": str(error),
            "automatic_trading_allowed": False, "paper_only": True,
        }


def build_conservative_tiers_from_contract_info(
    payload: dict, *, symbol: str, underlying_type: str,
    notional: float, now_ms: int, max_age_ms: int,
) -> dict:
    """Build a conservative single-tier estimate from public !contractInfo bks.

    Uses the current bracket's documented maximum leverage and the highest
    maintenance ratio across all brackets. The undocumented auxiliary cf field
    is deliberately ignored; maintenance amount is set to zero, which overstates
    maintenance and produces earlier estimated liquidation. This is not an
    exchange-equivalent liquidation model.
    """
    try:
        if not isinstance(payload, dict):
            raise ValueError("contractInfo payload must be an object")
        if payload.get("e") != "contractInfo":
            raise ValueError("payload is not a Binance contractInfo event")
        if (
            payload.get("s") != symbol
            or payload.get("ct") not in {"TRADIFI_PERPETUAL", "PERPETUAL"}
            or underlying_type not in {"EQUITY", "STOCK"}
        ):
            raise ValueError("contractInfo symbol or non-COIN equity candidate metadata mismatch")
        if payload.get("st") != 1:
            raise ValueError("contractInfo is not explicitly marked as USD-M symbol type")
        if payload.get("cs") != "TRADING":
            raise ValueError("contract is not in TRADING status")
        event_time = payload.get("E")
        if isinstance(event_time, bool) or not isinstance(event_time, int) or event_time <= 0:
            raise ValueError("contractInfo event time is invalid")
        if (
            isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0
            or isinstance(max_age_ms, bool) or not isinstance(max_age_ms, int) or max_age_ms <= 0
        ):
            raise ValueError("contractInfo freshness parameters are invalid")
        age = now_ms - event_time
        if age < 0 or age > max_age_ms:
            raise ValueError("contractInfo bracket data is stale or from the future")
        value = _finite(notional, "notional", positive=True)
        brackets = payload.get("bks")
        if not isinstance(brackets, list) or not brackets:
            raise ValueError("contractInfo has no public bracket update")
        parsed = []
        for item in brackets:
            if not isinstance(item, dict):
                raise ValueError("contractInfo bracket is invalid")
            floor = _finite(item.get("bnf"), "bracket floor", nonnegative=True)
            cap = _finite(item.get("bnc"), "bracket cap", positive=True)
            mmr = _finite(item.get("mmr"), "maintenance ratio", positive=True)
            max_leverage = _finite(item.get("ma"), "maximum leverage", positive=True)
            min_leverage = _finite(item.get("mi"), "minimum leverage", positive=True)
            if cap <= floor or mmr > 1 or max_leverage < 1 or min_leverage < 1 or min_leverage > max_leverage:
                raise ValueError("contractInfo bracket bounds or leverage values are invalid")
            parsed.append({
                "floor": floor, "cap": cap, "mmr": mmr,
                "max_leverage": max_leverage, "min_leverage": min_leverage,
            })
        parsed.sort(key=lambda item: item["floor"])
        for previous, current in zip(parsed, parsed[1:]):
            if current["floor"] < previous["cap"]:
                raise ValueError("contractInfo brackets overlap")
        matching = [
            item for index, item in enumerate(parsed)
            if item["floor"] <= value
            and (value < item["cap"] or (index == len(parsed) - 1 and value <= item["cap"]))
        ]
        if len(matching) != 1:
            raise ValueError("notional does not map to exactly one public bracket")
        current = matching[0]
        conservative_mmr = max(item["mmr"] for item in parsed)
        tier = {
            "max_notional": None,
            "initial_margin_rate": 1.0 / current["max_leverage"],
            "maintenance_margin_rate": conservative_mmr,
            "maintenance_amount": 0.0,
        }
        return {
            "status": "success",
            "symbol": symbol,
            "notional": value,
            "tiers": [tier],
            "current_bracket_max_leverage": current["max_leverage"],
            "conservative_maintenance_ratio": conservative_mmr,
            "source": "binance_public_contract_info_ws_bks_conservative",
            "source_event_time_ms": event_time,
            "source_age_ms": age,
            "auxiliary_cf_used": False,
            "conservative_overstatement": "highest maintenance ratio across all brackets; zero deduction",
            "automatic_trading_allowed": False,
            "paper_only": True,
        }
    except (ValueError, TypeError, ArithmeticError, AttributeError, OverflowError) as error:
        return {
            "status": "rejected", "allowed": False, "reason": str(error),
            "automatic_trading_allowed": False, "paper_only": True,
        }


def evaluate_tradfi_position_risk(
    *, symbol: str, side: str, quantity: float, entry_price: float,
    mark_price: float, isolated_margin: float, margin_tiers: list,
    leverage: float, project_max_leverage: float = 3.0,
    taker_fee_rate: float, funding_rate: float, funding_periods: int,
    adverse_gap_fraction: float, exit_slippage_fraction: float,
    funding_events: list | None = None,
    funding_info: dict | None = None,
    liquidation_fee_rate: float, market_take_bound: float,
    contract_rules_source: str, contract_rules_as_of_ms: int,
    margin_currency: str, settlement_currency: str,
    margin_tier_source: str, margin_tier_as_of_ms: int,
    fee_source: str, fee_as_of_ms: int, funding_source: str,
    inputs_as_of_ms: int,
) -> dict:
    """Estimate fee/funding/margin/liquidation and adverse gap loss for paper review.\n\n    ``project_max_leverage`` defaults to 3x. A value above 3x represents an\n    explicit operator-configured paper policy override; it never overrides\n    the exchange bracket, margin sufficiency, liquidation buffer or portfolio\n    risk gates, and this research calculator never grants entry permission.\n    """
    try:
        if not isinstance(symbol, str) or not symbol or symbol != symbol.strip().upper():
            raise ValueError("symbol is invalid")
        if side not in {"long", "short"}:
            raise ValueError("side must be long or short")
        if not isinstance(settlement_currency, str) or not settlement_currency.isalnum() or settlement_currency != settlement_currency.upper():
            raise ValueError("settlement_currency is invalid")
        if not isinstance(margin_currency, str) or not margin_currency.isalnum() or margin_currency != margin_currency.upper():
            raise ValueError("margin_currency is invalid")
        if margin_currency != settlement_currency:
            raise ValueError("cross-currency margin and settlement are not supported without verified FX evidence")
        if margin_tier_source != "binance_public_contract_info_ws_conservative":
            raise ValueError("margin tiers must come from the public conservative contractInfo normalizer")
        if contract_rules_source != "binance_usdm_exchange_info":
            raise ValueError("liquidation fee and market take bound must come from official exchangeInfo")
        if fee_source not in {
            "binance_published_tradfi_fee_schedule_usdt",
            "binance_published_tradfi_fee_schedule_usdc",
            "explicit_conservative_paper_assumption",
        }:
            raise ValueError("fee source must match the settlement-currency fee schedule or an explicit conservative paper assumption")
        if (
            fee_source == "binance_published_tradfi_fee_schedule_usdt"
            and settlement_currency != "USDT"
        ):
            raise ValueError("USDT fee schedule cannot be applied to a non-USDT settlement currency")
        if (
            fee_source == "binance_published_tradfi_fee_schedule_usdc"
            and settlement_currency not in {"USDC", "USD1"}
        ):
            raise ValueError("USDC fee schedule is only valid for non-USDT stablecoin settlement")
        if funding_source != "binance_public_funding_rate_history":
            raise ValueError("funding source must be Binance public funding rate history")
        if isinstance(inputs_as_of_ms, bool) or not isinstance(inputs_as_of_ms, int) or inputs_as_of_ms <= 0:
            raise ValueError("inputs_as_of_ms is invalid")
        for field, timestamp, max_age in (
            ("margin_tier_as_of_ms", margin_tier_as_of_ms, 30 * 86_400_000),
            ("fee_as_of_ms", fee_as_of_ms, 30 * 86_400_000),
            ("contract_rules_as_of_ms", contract_rules_as_of_ms, 30 * 86_400_000),
        ):
            if (
                isinstance(timestamp, bool) or not isinstance(timestamp, int)
                or timestamp <= 0 or timestamp > inputs_as_of_ms
                or inputs_as_of_ms - timestamp > max_age
            ):
                raise ValueError(f"{field} is stale or invalid")
        if isinstance(funding_periods, bool) or not isinstance(funding_periods, int) or not 0 <= funding_periods <= 100:
            raise ValueError("funding_periods must be between 0 and 100")
        qty = _finite(quantity, "quantity", positive=True)
        entry = _finite(entry_price, "entry_price", positive=True)
        mark = _finite(mark_price, "mark_price", positive=True)
        margin = _finite(isolated_margin, "isolated_margin", positive=True)
        used_leverage = _finite(leverage, "leverage", positive=True)
        project_leverage_cap = _finite(project_max_leverage, "project_max_leverage", positive=True)
        fee_rate = _finite(taker_fee_rate, "taker_fee_rate", nonnegative=True)
        funding = _finite(funding_rate, "funding_rate")
        if abs(funding) > 1:
            raise ValueError("funding_rate magnitude cannot exceed 100% per interval")
        if (
            not isinstance(funding_info, dict)
            or funding_info.get("status") != "success"
            or funding_info.get("symbol") != symbol
            or funding_info.get("source") != "binance_public_funding_info"
        ):
            raise ValueError("verified per-contract public fundingInfo is required")
        funding_info_time = funding_info.get("observed_at_ms")
        if (
            isinstance(funding_info_time, bool) or not isinstance(funding_info_time, int)
            or funding_info_time <= 0 or funding_info_time > inputs_as_of_ms
            or inputs_as_of_ms - funding_info_time > 86_400_000
        ):
            raise ValueError("per-contract fundingInfo is stale or from the future")
        funding_cap = _finite(funding_info.get("funding_rate_cap"), "funding_rate_cap", positive=True)
        funding_floor = _finite(funding_info.get("funding_rate_floor"), "funding_rate_floor")
        funding_interval_hours = funding_info.get("funding_interval_hours")
        if (
            funding_floor >= 0 or funding_floor < -0.02 or funding_cap > 0.02
            or isinstance(funding_interval_hours, bool)
            or not isinstance(funding_interval_hours, int)
            or funding_interval_hours not in {4, 8}
        ):
            raise ValueError("verified fundingInfo fields are invalid")
        if not funding_floor <= funding <= funding_cap:
            raise ValueError("projected funding rate exceeds the contract funding cap/floor")
        gap = _finite(adverse_gap_fraction, "adverse_gap_fraction", nonnegative=True)
        slip = _finite(exit_slippage_fraction, "exit_slippage_fraction", nonnegative=True)
        liq_fee = _finite(liquidation_fee_rate, "liquidation_fee_rate", nonnegative=True)
        take_bound = _finite(market_take_bound, "market_take_bound", positive=True)
        if take_bound > 1 or slip > take_bound:
            raise ValueError("exit slippage exceeds the official marketTakeBound")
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
                if rate_type == "Regular" and not funding_floor <= rate <= funding_cap:
                    raise ValueError("regular funding event exceeds the contract funding cap/floor")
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
        exchange_initial_margin_rate = float(maintenance_tier["initial_margin_rate"])
        if not math.isfinite(exchange_initial_margin_rate) or exchange_initial_margin_rate <= 0 or exchange_initial_margin_rate > 1:
            raise ValueError("exchange initial margin rate is invalid")
        exchange_max_leverage = 1.0 / exchange_initial_margin_rate
        if used_leverage > min(project_leverage_cap, exchange_max_leverage):
            raise ValueError("requested leverage exceeds project or exchange contract limit")
        minimum_margin_for_requested_leverage = notional_entry / used_leverage
        if margin < minimum_margin_for_requested_leverage:
            raise ValueError("isolated margin is below the amount required for the declared leverage")
        effective_leverage_from_margin = notional_entry / margin
        if effective_leverage_from_margin > min(project_leverage_cap, exchange_max_leverage):
            raise ValueError("actual leverage implied by isolated margin exceeds project or exchange limit")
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
            "margin_currency": margin_currency,
            "settlement_currency": settlement_currency,
            "notional_entry": notional_entry,
            "current_notional": current_notional,
            "leverage": used_leverage,
            "effective_leverage_from_margin": effective_leverage_from_margin,
            "minimum_margin_for_requested_leverage": minimum_margin_for_requested_leverage,
            "project_max_leverage": project_leverage_cap,
            "exchange_max_leverage": exchange_max_leverage,
            "entry_taker_fee_reserve": entry_fee,
            "exit_taker_fee_reserve": exit_fee_reserve,
            "exit_slippage_reserve": slippage_reserve,
            "liquidation_fee_rate": liq_fee,
            "market_take_bound": take_bound,
            "contract_rules_source": contract_rules_source,
            "contract_rules_as_of_ms": contract_rules_as_of_ms,
            "funding_cash_flow_estimate": funding_cash_flow,
            "funding_debit_reserve": funding_debit_reserve,
            "funding_method": funding_method,
            "funding_event_count": funding_event_count,
            "funding_interval_hours": funding_interval_hours,
            "funding_rate_cap": funding_cap,
            "funding_rate_floor": funding_floor,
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
