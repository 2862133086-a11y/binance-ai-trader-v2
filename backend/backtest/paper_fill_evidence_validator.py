"""Strict, read-only validation of immutable Paper fill evidence.

The caller must query the Paper database locally as its existing owner and pass
joined rows in memory. This module never opens a database, exports raw fills,
or changes execution parameters.
"""
from __future__ import annotations

import json
import math
from collections import Counter
from decimal import Decimal, InvalidOperation
from typing import Any

MAX_EVIDENCE_ROWS = 100_000
SUPPORTED_EVIDENCE_SCHEMA_VERSION = 1


class _EvidenceError(ValueError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _strict_object(payload: Any) -> dict[str, Any]:
    if isinstance(payload, dict):
        return payload
    if not isinstance(payload, str) or not payload:
        raise _EvidenceError("decision_context_missing_or_invalid")

    def reject_constant(_value: str):
        raise _EvidenceError("decision_context_non_finite")

    def reject_duplicates(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise _EvidenceError("decision_context_duplicate_key")
            result[key] = value
        return result

    try:
        value = json.loads(
            payload,
            parse_constant=reject_constant,
            object_pairs_hook=reject_duplicates,
        )
    except _EvidenceError:
        raise
    except (TypeError, ValueError, json.JSONDecodeError):
        raise _EvidenceError("decision_context_invalid_json") from None
    if not isinstance(value, dict):
        raise _EvidenceError("decision_context_not_object")
    return value


def _number(value: Any, field: str, *, positive: bool = False,
            nonnegative: bool = False) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise _EvidenceError(f"{field}_missing_or_invalid")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise _EvidenceError(f"{field}_missing_or_invalid") from None
    if not result.is_finite():
        raise _EvidenceError(f"{field}_non_finite")
    if positive and result <= 0:
        raise _EvidenceError(f"{field}_must_be_positive")
    if nonnegative and result < 0:
        raise _EvidenceError(f"{field}_must_be_nonnegative")
    return result


def _integer(value: Any, field: str, *, positive: bool = False,
             nonnegative: bool = False) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _EvidenceError(f"{field}_missing_or_invalid")
    if positive and value <= 0:
        raise _EvidenceError(f"{field}_must_be_positive")
    if nonnegative and value < 0:
        raise _EvidenceError(f"{field}_must_be_nonnegative")
    return value


def _required_text(value: Any, field: str, *, max_length: int = 128) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > max_length:
        raise _EvidenceError(f"{field}_missing_or_invalid")
    return value.strip()


def _validate_one(row: dict[str, Any]) -> dict[str, Any]:
    event_id = _required_text(row.get("event_id"), "event_id")
    _required_text(row.get("order_id"), "order_id")
    account_key = _required_text(row.get("account_key"), "account_key")
    intent_account_key = _required_text(
        row.get("intent_account_key"), "intent_account_key"
    )
    if account_key != intent_account_key:
        raise _EvidenceError("intent_account_mismatch")
    symbol = _required_text(row.get("symbol"), "symbol", max_length=40).upper()
    if not symbol.isascii() or not symbol.isalnum():
        raise _EvidenceError("symbol_invalid")
    if not symbol.endswith("USDT"):
        raise _EvidenceError("fee_quote_asset_unverified")
    side = row.get("side")
    if side not in ("BUY", "SELL"):
        raise _EvidenceError("side_invalid")

    schema_version = _integer(
        row.get("evidence_schema_version"),
        "evidence_schema_version",
        positive=True,
    )
    if schema_version != SUPPORTED_EVIDENCE_SCHEMA_VERSION:
        raise _EvidenceError("unsupported_evidence_schema_version")

    quantity = _number(row.get("fill_quantity"), "fill_quantity", positive=True)
    fill_price = _number(row.get("fill_price"), "fill_price", positive=True)
    fee = _number(row.get("fee"), "fee", nonnegative=True)
    fill_timestamp_s = _number(row.get("fill_timestamp"), "fill_timestamp", positive=True)
    if fill_timestamp_s > Decimal("4102444800"):
        raise _EvidenceError("fill_timestamp_out_of_range")
    fill_timestamp_ms_decimal = fill_timestamp_s * Decimal(1000)
    # SQLite stores epoch seconds as REAL; normalize sub-millisecond precision
    # rather than rejecting ordinary time.time() values.
    timestamp_ms = int(fill_timestamp_ms_decimal.to_integral_value())
    if timestamp_ms <= 0:
        raise _EvidenceError("fill_timestamp_invalid")

    context = _strict_object(row.get("decision_context_json"))
    context_version = _integer(
        context.get("decision_context_version"), "decision_context_version", positive=True
    )
    if context_version != 1:
        raise _EvidenceError("unsupported_decision_context_version")
    if context.get("decision_timestamp_unit") != "s":
        raise _EvidenceError("decision_timestamp_unit_invalid")
    if context.get("orderbook_snapshot_timestamp_unit") != "ms":
        raise _EvidenceError("orderbook_timestamp_unit_invalid")

    decision_s = _number(
        context.get("decision_timestamp"), "decision_timestamp", positive=True
    )
    if decision_s > Decimal("4102444800"):
        raise _EvidenceError("decision_timestamp_out_of_range")
    arrival_mid = _number(
        context.get("arrival_mid_price"), "arrival_mid_price", positive=True
    )
    regime = _required_text(context.get("market_regime"), "market_regime", max_length=80)
    regime_version = _required_text(
        context.get("market_regime_version"), "market_regime_version", max_length=80
    )
    book_timestamp_ms = _integer(
        context.get("orderbook_snapshot_timestamp"),
        "orderbook_snapshot_timestamp",
        positive=True,
    )
    if book_timestamp_ms > 4_102_444_800_000:
        raise _EvidenceError("orderbook_snapshot_timestamp_out_of_range")
    book_age_ms = _integer(
        context.get("orderbook_snapshot_age_ms"),
        "orderbook_snapshot_age_ms",
        nonnegative=True,
    )
    spread_bps = _number(context.get("spread_bps"), "spread_bps", nonnegative=True)
    bid_depth = _number(context.get("bid_depth_usdt"), "bid_depth_usdt", nonnegative=True)
    ask_depth = _number(context.get("ask_depth_usdt"), "ask_depth_usdt", nonnegative=True)

    decision_ms_decimal = decision_s * Decimal(1000)
    decision_ms = int(decision_ms_decimal.to_integral_value())
    if decision_ms > timestamp_ms:
        raise _EvidenceError("decision_after_fill")
    latency_ms = timestamp_ms - decision_ms
    expected_book_age = max(0, decision_ms - book_timestamp_ms)
    if abs(expected_book_age - book_age_ms) > 2:
        raise _EvidenceError("orderbook_age_mismatch")

    # The current calibrator groups by the regime string only. Include the
    # source regime version in that key so distinct classifier versions never
    # silently share a calibration bucket; retain both original fields too.
    calibration_regime = f"{regime}@{regime_version}"
    return {
        "event_id": event_id,
        "symbol": symbol,
        "side": side,
        "regime": calibration_regime,
        "market_regime": regime,
        "market_regime_version": regime_version,
        "timestamp_ms": timestamp_ms,
        "arrival_mid_price": str(arrival_mid),
        "fill_price": str(fill_price),
        "filled_quantity": str(quantity),
        "fee_quote": str(fee),
        "latency_ms": latency_ms,
        "orderbook_snapshot_timestamp_ms": book_timestamp_ms,
        "orderbook_snapshot_age_ms": book_age_ms,
        "spread_bps": str(spread_bps),
        "bid_depth_usdt": str(bid_depth),
        "ask_depth_usdt": str(ask_depth),
    }


def validate_paper_fill_evidence_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Validate joined evidence rows without modifying or exporting source data.

    Required row fields include event_id/order_id, account_key and matching
    intent_account_key, symbol/side from paper_orders, fill fields, context,
    and evidence_schema_version. The intent join must be account-scoped. The fee is
    interpreted as quote-currency fee (USDT for current supported markets).
    """
    if not isinstance(rows, list) or not rows or len(rows) > MAX_EVIDENCE_ROWS:
        raise ValueError("rows must be a non-empty bounded list")

    accepted = []
    rejected = []
    reasons = Counter()
    for index, row in enumerate(rows):
        try:
            if not isinstance(row, dict):
                raise _EvidenceError("row_not_object")
            accepted.append(_validate_one(row))
        except _EvidenceError as error:
            event_id = row.get("event_id") if isinstance(row, dict) else None
            rejected.append({
                "row_index": index,
                "event_id": event_id if isinstance(event_id, str) else None,
                "reason": error.reason,
            })
            reasons[error.reason] += 1

    return {
        "validator_schema_version": 1,
        "source_row_count": len(rows),
        "accepted_count": len(accepted),
        "rejected_count": len(rejected),
        "rejection_reasons": dict(sorted(reasons.items())),
        "calibration_samples": accepted,
        "rejected_rows": rejected,
        "raw_evidence_modified": False,
        "parameter_updates_applied": False,
        "trading_authorized": False,
    }
