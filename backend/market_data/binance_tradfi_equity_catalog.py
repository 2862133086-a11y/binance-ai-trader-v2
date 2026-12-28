"""Fail-closed discovery for Binance-listed TradFi perpetual contracts.

Only public exchange metadata is consumed. This module never authenticates,
creates orders, or treats an unknown TradFi product as an equity contract.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any


@dataclass(frozen=True)
class EquityPerpetual:
    symbol: str
    pair: str
    base_asset: str
    quote_asset: str
    margin_asset: str
    settlement_asset: str | None
    settlement_asset_source: str | None
    liquidation_fee_rate: str | None
    market_take_bound: str | None
    status: str
    contract_type: str
    underlying_type: str
    underlying_subtype: tuple[str, ...]
    onboard_date_ms: int | None
    raw_filters: tuple[dict[str, Any], ...]
    tradable: bool
    classification_evidence: str


def _text(value: Any) -> str:
    return value.strip().upper() if isinstance(value, str) else ""


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        result = int(value)
    except (TypeError, ValueError):
        return None
    return result if result > 0 else None


def _positive_decimal_text(value: Any) -> str | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not number.is_finite() or number <= 0:
        return None
    return format(number, "f")


def _subtypes(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(sorted({_text(item) for item in value if _text(item)}))


def _is_individual_equity(record: dict[str, Any]) -> bool:
    """Require explicit exchange metadata; never infer from a ticker string."""
    underlying_type = _text(record.get("underlyingType"))
    subtypes = set(_subtypes(record.get("underlyingSubType")))
    # Binance's public product taxonomy describes stock perps as an equity
    # subset; the public exchangeInfo schema does not enumerate the subtype
    # values. EQUITY is therefore only a candidate classifier until a live
    # stock response and its subtype are captured and verified.
    if underlying_type not in {"EQUITY", "STOCK"} or not subtypes:
        return False
    excluded = {"ETF", "ETN", "INDEX", "COMMODITY", "FOREX", "FX", "FUND"}
    return not bool(subtypes & excluded)


def discover_listed_equity_perpetuals(payload: dict[str, Any]) -> tuple[EquityPerpetual, ...]:
    """Return non-COIN stock candidates, including paused status for audit.

    The input must be the full response from Binance USDⓈ-M Futures
    GET /fapi/v1/exchangeInfo. Missing/ambiguous metadata fails closed.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("symbols"), list):
        raise ValueError("Binance exchangeInfo payload is missing symbols")
    found: list[EquityPerpetual] = []
    seen: set[str] = set()
    for item in payload["symbols"]:
        if not isinstance(item, dict):
            continue
        symbol = _text(item.get("symbol"))
        pair = _text(item.get("pair"))
        contract_type = _text(item.get("contractType"))
        status = _text(item.get("status"))
        if not symbol or symbol in seen:
            continue
        if contract_type not in {"TRADIFI_PERPETUAL", "PERPETUAL"}:
            continue
        if not _is_individual_equity(item):
            continue
        base_asset = _text(item.get("baseAsset"))
        quote_asset = _text(item.get("quoteAsset"))
        margin_asset = _text(item.get("marginAsset"))
        if not pair or not base_asset or not quote_asset or not margin_asset:
            continue
        filters = item.get("filters")
        if not isinstance(filters, list) or not filters:
            continue
        safe_filters = tuple(x.copy() for x in filters if isinstance(x, dict))
        if not safe_filters:
            continue
        seen.add(symbol)
        explicit_settlement = _text(item.get("settleAsset") or item.get("settlementAsset"))
        settlement_asset = explicit_settlement or (
            margin_asset if contract_type in {"PERPETUAL", "TRADIFI_PERPETUAL"} else ""
        )
        settlement_source = (
            "explicit_settlement_field" if explicit_settlement
            else "binance_usdm_marginAsset_semantics" if settlement_asset
            else None
        )
        found.append(EquityPerpetual(
            symbol=symbol,
            pair=pair,
            base_asset=base_asset,
            quote_asset=quote_asset,
            margin_asset=margin_asset,
            settlement_asset=settlement_asset or None,
            settlement_asset_source=settlement_source,
            liquidation_fee_rate=_positive_decimal_text(item.get("liquidationFee")),
            market_take_bound=_positive_decimal_text(item.get("marketTakeBound")),
            status=status,
            contract_type=contract_type,
            underlying_type=_text(item.get("underlyingType")),
            underlying_subtype=_subtypes(item.get("underlyingSubType")),
            onboard_date_ms=_positive_int(item.get("onboardDate")),
            raw_filters=safe_filters,
            tradable=status == "TRADING",
            classification_evidence="candidate_only_live_value_unverified",
        ))
    return tuple(sorted(found, key=lambda contract: contract.symbol))


def build_catalog_snapshot(payload: dict[str, Any], *, observed_at_ms: int) -> dict[str, Any]:
    """Capture all non-COIN USD-M symbols for versioned product change auditing."""
    if isinstance(observed_at_ms, bool) or not isinstance(observed_at_ms, int) or observed_at_ms <= 0:
        raise ValueError("observed_at_ms must be a positive integer")
    if not isinstance(payload, dict) or not isinstance(payload.get("symbols"), list):
        raise ValueError("Binance exchangeInfo payload is missing symbols")
    catalog = []
    seen = set()
    for item in payload["symbols"]:
        if not isinstance(item, dict):
            continue
        contract_type = _text(item.get("contractType"))
        underlying_type = _text(item.get("underlyingType"))
        if underlying_type == "COIN":
            continue
        symbol = _text(item.get("symbol"))
        if not symbol or symbol in seen:
            continue
        seen.add(symbol)
        underlying_type = _text(item.get("underlyingType"))
        subtypes = list(_subtypes(item.get("underlyingSubType")))
        candidate = _is_individual_equity(item)
        filters = item.get("filters")
        safe_filters = [dict(value) for value in filters if isinstance(value, dict)] if isinstance(filters, list) else []
        margin_asset = _text(item.get("marginAsset")) or None
        explicit_settlement = _text(item.get("settleAsset") or item.get("settlementAsset")) or None
        settlement_asset = explicit_settlement or (
            margin_asset if contract_type in {"PERPETUAL", "TRADIFI_PERPETUAL"} else None
        )
        settlement_source = (
            "explicit_settlement_field" if explicit_settlement
            else "binance_usdm_marginAsset_semantics" if settlement_asset
            else None
        )
        catalog.append({
            "symbol": symbol,
            "pair": _text(item.get("pair")) or None,
            "base_asset": _text(item.get("baseAsset")) or None,
            "quote_asset": _text(item.get("quoteAsset")) or None,
            "margin_asset": margin_asset,
            "settlement_asset": settlement_asset,
            "settlement_asset_source": settlement_source,
            "settlement_asset_verified": settlement_asset is not None,
            "liquidation_fee_rate": _positive_decimal_text(item.get("liquidationFee")),
            "market_take_bound": _positive_decimal_text(item.get("marketTakeBound")),
            "status": _text(item.get("status")) or "UNKNOWN",
            "tradable": _text(item.get("status")) == "TRADING",
            "contract_type": contract_type,
            "underlying_type": underlying_type or None,
            "underlying_subtype": subtypes,
            "classification_candidate": candidate,
            "classification_evidence": (
                "candidate_only_live_value_unverified" if candidate
                else "not_confirmed_individual_stock"
            ),
            "onboard_date_ms": _positive_int(item.get("onboardDate")),
            "filters": safe_filters,
        })
    catalog.sort(key=lambda value: value["symbol"])
    candidate_count = sum(bool(item["classification_candidate"]) for item in catalog)
    return {
        "source": "binance_usdm_exchange_info",
        "contract_type": "BINANCE_USDM_NON_COIN_CANDIDATES",
        "observed_at_ms": observed_at_ms,
        "count": len(catalog),
        "candidate_count": candidate_count,
        "symbols": catalog,
        "classification_values_verified": False,
        "automatic_trading_allowed": False,
        "reason": (
            "Complete non-COIN USD-M perpetual candidate snapshot. Individual-stock classification "
            "values are not enumerated in the public schema; STOCK is only a candidate label "
            "until a sanitized live exchangeInfo response is captured. No contract is enabled."
        ),
    }


def discover_usdm_individual_stock_perpetuals(
    payload: dict[str, Any], *, settlement_assets: tuple[str, ...] = ("USDT", "USDC"),
) -> tuple[EquityPerpetual, ...]:
    """Discover individually classified USD-M stock perpetual candidates.

    Settlement assets are kept explicit and segregated. A symbol suffix alone
    never establishes quote, margin, or settlement currency; all three must
    match the exchangeInfo record and the allowed currency set.
    """
    if (
        not isinstance(settlement_assets, (tuple, list, set))
        or not settlement_assets
        or any(
            not isinstance(item, str) or item != item.strip().upper()
            or item not in {"USDT", "USDC"}
            for item in settlement_assets
        )
    ):
        raise ValueError("settlement_assets must contain only USDT and/or USDC")
    allowed_assets = set(settlement_assets)
    candidates = discover_listed_equity_perpetuals(payload)
    result = []
    for contract in candidates:
        if contract.contract_type not in {"TRADIFI_PERPETUAL", "PERPETUAL"}:
            continue
        settlement = contract.settlement_asset
        if (
            settlement not in allowed_assets
            or contract.quote_asset != settlement
            or contract.margin_asset != settlement
            or not contract.symbol.endswith(settlement)
        ):
            continue
        if not contract.underlying_subtype:
            continue
        result.append(contract)
    return tuple(sorted(result, key=lambda item: item.symbol))


def discover_usdt_individual_stock_perpetuals(
    payload: dict[str, Any],
) -> tuple[EquityPerpetual, ...]:
    """Backward-compatible discovery of USDT-settled stock candidates only."""
    return discover_usdm_individual_stock_perpetuals(
        payload, settlement_assets=("USDT",),
    )


def discover_usdc_individual_stock_perpetuals(
    payload: dict[str, Any],
) -> tuple[EquityPerpetual, ...]:
    """Discover USDC-settled stock candidates without converting USDT balances."""
    return discover_usdm_individual_stock_perpetuals(
        payload, settlement_assets=("USDC",),
    )
