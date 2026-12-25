"""Settlement-currency isolation for Binance TradFi perpetual paper accounting.

No FX is inferred here. Balances and reserved margin remain segregated by the
contract's explicit marginAsset (the exchangeInfo settlement/margin currency).
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re


_CURRENCY = re.compile(r"^[A-Z0-9]{2,12}$")


def _amount(value, field: str, *, allow_zero: bool = True) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a finite decimal amount")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{field} must be a finite decimal amount") from None
    if not result.is_finite() or (result < 0 if allow_zero else result <= 0):
        raise ValueError(f"{field} is outside the allowed range")
    return result


def _currency(value, field: str = "currency") -> str:
    if not isinstance(value, str) or not _CURRENCY.fullmatch(value):
        raise ValueError(f"{field} is invalid")
    return value


def settlement_currency(contract: dict) -> str:
    """Read the explicit exchangeInfo marginAsset; never infer from symbol suffix."""
    if not isinstance(contract, dict):
        raise ValueError("contract must be an object")
    margin_asset = _currency(contract.get("margin_asset") or contract.get("marginAsset"),
                             "margin_asset")
    declared_settlement = contract.get("settlement_asset") or contract.get("settlementAsset")
    if declared_settlement is not None and _currency(declared_settlement, "settlement_asset") != margin_asset:
        raise ValueError("settlement_asset conflicts with Binance marginAsset")
    return margin_asset


def available_margin_by_currency(
    balances: dict[str, object], reserved: dict[str, object],
) -> dict[str, str]:
    """Return segregated available balances; currencies are never added together."""
    if not isinstance(balances, dict) or not isinstance(reserved, dict):
        raise ValueError("balances and reserved must be currency maps")
    result = {}
    for raw_currency in set(balances) | set(reserved):
        currency = _currency(raw_currency)
        balance = _amount(balances.get(currency, 0), f"{currency} balance")
        held = _amount(reserved.get(currency, 0), f"{currency} reserved")
        if held > balance:
            raise ValueError(f"{currency} reserved margin exceeds its balance")
        result[currency] = str(balance - held)
    return dict(sorted(result.items()))


def authorize_contract_margin(
    contract: dict, *, balances: dict[str, object],
    reserved: dict[str, object], required_margin: object,
) -> dict:
    """Check one contract only against its own settlement/margin currency."""
    currency = settlement_currency(contract)
    available = available_margin_by_currency(balances, reserved)
    required = _amount(required_margin, "required_margin")
    currency_available = Decimal(available.get(currency, "0"))
    allowed = required > 0 and currency_available >= required
    return {
        "allowed": allowed,
        "currency": currency,
        "required_margin": str(required),
        "available_margin": str(currency_available),
        "breach": None if allowed else f"insufficient_{currency}_margin",
        "fx_conversion_performed": False,
        "cross_currency_aggregation_performed": False,
        "automatic_trading_allowed": False,
        "paper_only": True,
    }
