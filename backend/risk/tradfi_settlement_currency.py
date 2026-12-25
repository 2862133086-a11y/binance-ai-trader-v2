"""Settlement and margin currency isolation for Binance TradFi contracts.

No FX is inferred here. marginAsset is used only for margin availability;
settlement currency must be explicitly present in contract-specific evidence.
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


def margin_currency(contract: dict) -> str:
    """Read exchangeInfo.marginAsset; never infer from a symbol suffix."""
    if not isinstance(contract, dict):
        raise ValueError("contract must be an object")
    return _currency(contract.get("margin_asset") or contract.get("marginAsset"),
                     "margin_asset")


def settlement_currency(contract: dict) -> str:
    """Require an explicit contract-specific settlement asset; no marginAsset fallback."""
    if not isinstance(contract, dict):
        raise ValueError("contract must be an object")
    value = contract.get("settlement_asset") or contract.get("settlementAsset") or contract.get("settleAsset")
    if value is None and contract.get("settlement_asset_source") == "binance_usdm_marginAsset_semantics":
        value = margin_currency(contract)
    if value is None:
        raise ValueError("settlement_asset is missing and no USD-M marginAsset settlement evidence is present")
    return _currency(value, "settlement_asset")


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
    """Check marginAsset balance and require separately verified settlement currency."""
    try:
        margin_ccy = margin_currency(contract)
        settle_ccy = settlement_currency(contract)
    except ValueError as error:
        return {
            "allowed": False, "status": "rejected",
            "reason": str(error), "margin_currency": None,
            "settlement_currency": None, "settlement_currency_verified": False,
            "fx_conversion_performed": False,
            "cross_currency_aggregation_performed": False,
            "automatic_trading_allowed": False, "paper_only": True,
        }
    available = available_margin_by_currency(balances, reserved)
    required = _amount(required_margin, "required_margin")
    currency_available = Decimal(available.get(margin_ccy, "0"))
    settlement_balance_present = (
        settle_ccy in balances
        and _amount(balances[settle_ccy], f"{settle_ccy} settlement balance") > 0
    )
    allowed = (
        required > 0 and currency_available >= required
        and settlement_balance_present
    )
    return {
        "status": "success" if allowed else "rejected",
        "allowed": allowed,
        "margin_currency": margin_ccy,
        "settlement_currency": settle_ccy,
        "settlement_currency_verified": True,
        "required_margin": str(required),
        "available_margin": str(currency_available),
        "breach": (
            None if allowed else
            "missing_settlement_currency_balance" if not settlement_balance_present else
            f"insufficient_{margin_ccy}_margin"
        ),
        "fx_conversion_performed": False,
        "cross_currency_aggregation_performed": False,
        "automatic_trading_allowed": False,
        "paper_only": True,
    }
