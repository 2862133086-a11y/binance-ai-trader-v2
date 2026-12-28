"""Strict, read-only validation of immutable Paper fill evidence.

The caller must query the Paper database locally as its existing owner and pass
joined rows in memory. This module never opens a database, exports raw fills,
or changes execution parameters.
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from decimal import Decimal, InvalidOperation
from typing import Any

MAX_EVIDENCE_ROWS = 100_000
SUPPORTED_EVIDENCE_SCHEMA_VERSION = 1


class _EvidenceError(ValueError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _strict_object(payload: Any, *, prefix: str = "decision_context") -> dict[str, Any]:
    if isinstance(payload, dict):
        return payload
    if not isinstance(payload, str) or not payload:
        raise _EvidenceError(f"{prefix}_missing_or_invalid")

    def reject_constant(_value: str):
        raise _EvidenceError(f"{prefix}_non_finite")

    def reject_duplicates(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise _EvidenceError(f"{prefix}_duplicate_key")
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
        raise _EvidenceError(f"{prefix}_invalid_json") from None
    if not isinstance(value, dict):
        raise _EvidenceError(f"{prefix}_not_object")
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


def _validate_one(
    row: dict[str, Any],
    contract_metadata_by_symbol: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    event_id = _required_text(row.get("event_id"), "event_id")
    order_id = _required_text(row.get("order_id"), "order_id")
    event_order_id = _required_text(row.get("event_order_id"), "event_order_id")
    if order_id != event_order_id:
        raise _EvidenceError("event_order_mismatch")
    account_key = _required_text(row.get("account_key"), "account_key")
    intent_account_key = _required_text(
        row.get("intent_account_key"), "intent_account_key"
    )
    if account_key != intent_account_key:
        raise _EvidenceError("intent_account_mismatch")
    intent_schema_version = _integer(
        row.get("intent_schema_version"), "intent_schema_version", positive=True
    )
    if intent_schema_version not in (1, 2):
        raise _EvidenceError("unsupported_intent_schema_version")
    intent_type = row.get("intent_type")
    if intent_type not in ("OPEN", "CLOSE"):
        raise _EvidenceError("intent_type_invalid")
    intent_payload_json = row.get("intent_payload_json")
    intent_payload_hash = _required_text(
        row.get("intent_payload_hash"), "intent_payload_hash", max_length=64
    )
    if (len(intent_payload_hash) != 64
            or any(char not in "0123456789abcdef" for char in intent_payload_hash)):
        raise _EvidenceError("intent_payload_hash_invalid")
    if not isinstance(intent_payload_json, str) or not intent_payload_json:
        raise _EvidenceError("intent_payload_missing_or_invalid")
    if hashlib.sha256(intent_payload_json.encode("utf-8")).hexdigest() != intent_payload_hash:
        raise _EvidenceError("intent_payload_hash_mismatch")
    intent_payload = _strict_object(intent_payload_json, prefix="intent_payload")
    if intent_payload.get("intent_type") != intent_type:
        raise _EvidenceError("intent_type_mismatch")
    symbol = _required_text(row.get("symbol"), "symbol", max_length=40).upper()
    if not symbol.isascii() or not symbol.isalnum():
        raise _EvidenceError("symbol_invalid")
    if not symbol.endswith("USDT"):
        raise _EvidenceError("fee_quote_asset_unverified")
    side = row.get("side")
    if side not in ("BUY", "SELL"):
        raise _EvidenceError("side_invalid")
    intent_side = intent_payload.get("side")
    expected_order_side = (
        ("BUY" if intent_side == "long" else "SELL")
        if intent_type == "OPEN"
        else ("SELL" if intent_side == "long" else "BUY")
    )
    if intent_side not in ("long", "short") or side != expected_order_side:
        raise _EvidenceError("intent_order_side_mismatch")
    intent_symbol = intent_payload.get("symbol")
    if intent_symbol != symbol:
        raise _EvidenceError("intent_symbol_mismatch")
    order_quantity = _number(row.get("order_quantity"), "order_quantity", positive=True)
    intent_quantity = _number(
        intent_payload.get("quantity"), "intent_quantity", positive=True
    )
    if order_quantity != intent_quantity:
        raise _EvidenceError("intent_order_quantity_mismatch")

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
    event_timestamp_s = _number(
        row.get("event_timestamp"), "event_timestamp", positive=True
    )
    if event_timestamp_s != fill_timestamp_s:
        raise _EvidenceError("fill_event_timestamp_mismatch")
    if fill_timestamp_s > Decimal("4102444800"):
        raise _EvidenceError("fill_timestamp_out_of_range")
    fill_timestamp_ms_decimal = fill_timestamp_s * Decimal(1000)
    # SQLite stores epoch seconds as REAL; normalize sub-millisecond precision
    # rather than rejecting ordinary time.time() values.
    timestamp_ms = int(fill_timestamp_ms_decimal.to_integral_value())
    if timestamp_ms <= 0:
        raise _EvidenceError("fill_timestamp_invalid")

    context = _strict_object(row.get("decision_context_json"))
    context_fields = (
        "decision_timestamp", "decision_timestamp_unit", "arrival_mid_price",
        "market_regime", "market_regime_version",
        "orderbook_snapshot_timestamp", "orderbook_snapshot_timestamp_unit",
        "orderbook_snapshot_age_ms", "spread_bps", "bid_depth_usdt",
        "ask_depth_usdt", "decision_context_version",
    )
    # CLOSE intents currently do not persist the decision-time market snapshot.
    # Classify this known structural gap explicitly instead of counting it as a
    # generic context mismatch or silently treating it as random missingness.
    if intent_type == "CLOSE" and any(
        field not in intent_payload or intent_payload.get(field) is None
        for field in context_fields
    ):
        raise _EvidenceError("close_context_missing")
    for field in context_fields:
        if context.get(field) != intent_payload.get(field):
            raise _EvidenceError("decision_context_intent_mismatch")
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
    # The downstream calibrator limits its grouping key to 80 characters.
    # Fail closed rather than truncate or mix classifier versions.
    calibration_regime = f"{regime}@{regime_version}"
    if len(calibration_regime) > 80:
        raise _EvidenceError("calibration_regime_key_too_long")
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

    # Schema v2 fixes the order target notional at registration time. The
    # metadata map is supplied by the trusted caller from a verified Binance
    # live exchangeInfo capture; the validator never fetches network data.
    notional_fields = {
        "target_notional_quote", "notional_quote_asset",
        "notional_reference_price", "notional_reference_price_kind",
        "notional_reference_timestamp_ms", "notional_calculation_version",
    }
    if intent_schema_version == 2:
        unknown_notional_fields = {
            key for key in intent_payload
            if key.startswith("notional_") and key not in notional_fields
        }
        if unknown_notional_fields:
            raise _EvidenceError("unknown_notional_field")
        quote_asset = _required_text(
            intent_payload.get("notional_quote_asset"), "notional_quote_asset",
            max_length=16,
        )
        metadata = (
            contract_metadata_by_symbol.get(symbol)
            if isinstance(contract_metadata_by_symbol, dict) else None
        )
        if not isinstance(metadata, dict):
            raise _EvidenceError("verified_contract_metadata_missing")
        if (
            metadata.get("source") != "binance_live_exchange_info_verified"
            or metadata.get("symbol") != symbol
            or metadata.get("quoteAsset") != quote_asset
            or metadata.get("status") != "TRADING"
            or metadata.get("contractType") != "PERPETUAL"
        ):
            raise _EvidenceError("verified_contract_metadata_mismatch")
        target_notional = _number(
            intent_payload.get("target_notional_quote"),
            "target_notional_quote", positive=True,
        )
        reference_price = _number(
            intent_payload.get("notional_reference_price"),
            "notional_reference_price", positive=True,
        )
        if intent_payload.get("notional_reference_price_kind") != "arrival_mid":
            raise _EvidenceError("notional_reference_price_kind_invalid")
        reference_timestamp_ms = _integer(
            intent_payload.get("notional_reference_timestamp_ms"),
            "notional_reference_timestamp_ms", positive=True,
        )
        calculation_version = _integer(
            intent_payload.get("notional_calculation_version"),
            "notional_calculation_version", positive=True,
        )
        if calculation_version != 1:
            raise _EvidenceError("unsupported_notional_calculation_version")
        if reference_price != arrival_mid:
            raise _EvidenceError("notional_reference_price_context_mismatch")
        if reference_timestamp_ms != decision_ms:
            raise _EvidenceError("notional_reference_timestamp_context_mismatch")
        if target_notional != order_quantity * reference_price:
            raise _EvidenceError("target_notional_calculation_mismatch")
        notional_tier_status = "verified_v2"
    else:
        quote_asset = None
        target_notional = None
        reference_price = None
        reference_timestamp_ms = None
        notional_tier_status = "unavailable_legacy_schema"

    # The source regime version is part of the bounded calibration key.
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
        "notional_tier_status": notional_tier_status,
        "target_notional_quote": str(target_notional) if target_notional is not None else None,
        "notional_quote_asset": quote_asset,
        "notional_reference_price": str(reference_price) if reference_price is not None else None,
        "notional_reference_timestamp_ms": reference_timestamp_ms,
    }


def validate_paper_fill_evidence_rows(
    rows: list[dict[str, Any]], *,
    contract_metadata_by_symbol: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate joined evidence rows without modifying or exporting source data.

    Required row fields include matching event/order/account identifiers,
    matching event/fill timestamps, matching intent_account_key, intent
    schema/type/payload/hash, order symbol/side/quantity,
    fill fields, context, and evidence_schema_version. The intent join must be
    account-scoped and its payload hash is re-verified. Schema v2 additionally
    requires caller-supplied verified Binance contract metadata keyed by symbol.
    The fee is interpreted as quote-currency fee (USDT for current supported markets).
    """
    if not isinstance(rows, list) or len(rows) > MAX_EVIDENCE_ROWS:
        raise ValueError("rows must be a bounded list")

    accepted = []
    rejected = []
    reasons = Counter()
    seen_event_ids = set()
    validated = []
    for index, row in enumerate(rows):
        try:
            if not isinstance(row, dict):
                raise _EvidenceError("row_not_object")
            candidate_event_id = row.get("event_id")
            if isinstance(candidate_event_id, str):
                if candidate_event_id in seen_event_ids:
                    raise _EvidenceError("duplicate_event_id")
                seen_event_ids.add(candidate_event_id)
            sample = _validate_one(row, contract_metadata_by_symbol)
            validated.append((index, sample))
        except _EvidenceError as error:
            event_id = row.get("event_id") if isinstance(row, dict) else None
            rejected.append({
                "row_index": index,
                "event_id": event_id if isinstance(event_id, str) else None,
                "reason": error.reason,
            })
            reasons[error.reason] += 1

    # A millisecond timestamp is not a unique fill identifier: multiple
    # orders/partial fills can legitimately share it. Since the downstream
    # calibrator currently requires strictly increasing timestamps and the
    # evidence schema has no trustworthy sub-ms sequence key, quarantine the
    # entire conflicting time bucket rather than keeping an arbitrary row.
    buckets = {}
    for index, sample in validated:
        key = (
            sample["symbol"], sample["regime"], sample["side"],
            sample["timestamp_ms"],
        )
        buckets.setdefault(key, []).append((index, sample))
    conflicted_indices = set()
    for bucket in buckets.values():
        if len(bucket) > 1:
            for index, sample in bucket:
                conflicted_indices.add(index)
                rejected.append({
                    "row_index": index,
                    "event_id": sample["event_id"],
                    "reason": "timestamp_collision_bucket",
                })
                reasons["timestamp_collision_bucket"] += 1
    accepted = [
        sample for index, sample in validated
        if index not in conflicted_indices
    ]
    rejected.sort(key=lambda item: item["row_index"])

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
