"""Fail-closed discovery for Binance-listed TradFi perpetual contracts.

Only public exchange metadata is consumed. This module never authenticates,
creates orders, or treats an unknown TradFi product as an equity contract.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class EquityPerpetual:
    symbol: str
    pair: str
    base_asset: str
    quote_asset: str
    margin_asset: str
    settlement_asset: str | None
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


def _subtypes(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(sorted({_text(item) for item in value if _text(item)}))


def _is_individual_equity(record: dict[str, Any]) -> bool:
    """Require explicit exchange metadata; never infer from a ticker string."""
    underlying_type = _text(record.get("underlyingType"))
    subtypes = set(_subtypes(record.get("underlyingSubType")))
    # Binance documents the field names but does not enumerate stock values.
    # STOCK remains a candidate classifier, not verified production evidence.
    if underlying_type != "STOCK":
        return False
    excluded = {"ETF", "ETN", "INDEX", "COMMODITY", "FOREX", "FX", "FUND"}
    return not bool(subtypes & excluded)


def discover_listed_equity_perpetuals(payload: dict[str, Any]) -> tuple[EquityPerpetual, ...]:
    """Return only currently trading, explicitly classified stock perps.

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
        if contract_type != "TRADIFI_PERPETUAL":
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
        found.append(EquityPerpetual(
            symbol=symbol,
            pair=pair,
            base_asset=base_asset,
            quote_asset=quote_asset,
            margin_asset=margin_asset,
            settlement_asset=_text(item.get("settleAsset") or item.get("settlementAsset")) or None,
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
    if isinstance(observed_at_ms, bool) or not isinstance(observed_at_ms, int) or observed_at_ms <= 0:
        raise ValueError("observed_at_ms must be a positive integer")
    contracts = discover_listed_equity_perpetuals(payload)
    return {
        "source": "binance_usdm_exchange_info",
        "contract_type": "TRADIFI_PERPETUAL",
        "observed_at_ms": observed_at_ms,
        "count": len(contracts),
        "symbols": [
            {
                "symbol": c.symbol,
                "pair": c.pair,
                "base_asset": c.base_asset,
                "quote_asset": c.quote_asset,
                "margin_asset": c.margin_asset,
                "settlement_asset": c.settlement_asset,
                "settlement_asset_verified": c.settlement_asset is not None,
                "status": c.status,
                "tradable": c.tradable,
                "classification_evidence": c.classification_evidence,
                "underlying_type": c.underlying_type,
                "underlying_subtype": list(c.underlying_subtype),
                "onboard_date_ms": c.onboard_date_ms,
                "filters": list(c.raw_filters),
            }
            for c in contracts
        ],
        "classification_values_verified": False,
        "automatic_trading_allowed": False,
        "reason": (
            "Candidate discovery only. Official Binance schema documents underlyingType/"
            "underlyingSubType field names but does not enumerate individual-stock values; "
            "a sanitized live exchangeInfo response is still required. Contract-specific "
            "rules and account-region eligibility also require separate validation."
        ),
    }
