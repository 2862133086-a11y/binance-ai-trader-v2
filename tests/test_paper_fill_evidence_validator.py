import copy
import hashlib
import json

import pytest

from backend.backtest.paper_fill_evidence_validator import (
    validate_paper_fill_evidence_rows,
)


def _row(**changes):
    context = {
        "decision_context_version": 1,
        "decision_timestamp": 1_700_000_000.1,
        "decision_timestamp_unit": "s",
        "arrival_mid_price": 100.0,
        "market_regime": "normal",
        "market_regime_version": "regime-v2",
        "orderbook_snapshot_timestamp": 1_699_999_999_999,
        "orderbook_snapshot_timestamp_unit": "ms",
        "orderbook_snapshot_age_ms": 101,
        "spread_bps": 2.5,
        "bid_depth_usdt": 12000.0,
        "ask_depth_usdt": 15000.0,
    }
    intent = {
        **context,
        "intent_type": "OPEN",
        "symbol": "BTCUSDT",
        "side": "long",
        "quantity": 0.5,
    }
    intent_json = json.dumps(
        intent, ensure_ascii=False, allow_nan=False,
        sort_keys=True, separators=(",", ":"),
    )
    row = {
        "event_id": "paper-fill-001",
        "order_id": "paper-order-001",
        "event_order_id": "paper-order-001",
        "event_timestamp": 1_700_000_000.123,
        "account_key": "paper-main",
        "intent_account_key": "paper-main",
        "intent_schema_version": 1,
        "intent_type": "OPEN",
        "intent_payload_json": intent_json,
        "intent_payload_hash": hashlib.sha256(intent_json.encode("utf-8")).hexdigest(),
        "symbol": "BTCUSDT",
        "side": "BUY",
        "order_quantity": 0.5,
        "fill_quantity": 0.25,
        "fill_price": 100.2,
        "fee": 0.02505,
        "fill_timestamp": 1_700_000_000.123,
        "evidence_schema_version": 1,
        "decision_context_json": json.dumps(context),
    }
    row.update(changes)
    return row


def _row_with_context_changes(**context_changes):
    row = _row()
    context = json.loads(row["decision_context_json"])
    intent = json.loads(row["intent_payload_json"])
    context.update(context_changes)
    intent.update(context_changes)
    intent_json = json.dumps(
        intent, ensure_ascii=False, allow_nan=False,
        sort_keys=True, separators=(",", ":"),
    )
    row["decision_context_json"] = json.dumps(context)
    row["intent_payload_json"] = intent_json
    row["intent_payload_hash"] = hashlib.sha256(intent_json.encode("utf-8")).hexdigest()
    return row


def test_valid_evidence_becomes_calibration_sample_without_mutating_source():
    rows = [_row()]
    original = copy.deepcopy(rows)

    report = validate_paper_fill_evidence_rows(rows)

    assert rows == original
    assert report["source_row_count"] == 1
    assert report["accepted_count"] == 1
    assert report["rejected_count"] == 0
    sample = report["calibration_samples"][0]
    assert sample["symbol"] == "BTCUSDT"
    assert sample["regime"] == "normal@regime-v2"
    assert sample["market_regime"] == "normal"
    assert sample["market_regime_version"] == "regime-v2"
    assert sample["timestamp_ms"] == 1_700_000_000_123
    assert sample["latency_ms"] == 23
    assert sample["fee_quote"] == "0.02505"
    assert sample["notional_tier_status"] == "unavailable_legacy_schema"
    assert sample["target_notional_quote"] is None
    assert sample["orderbook_snapshot_age_ms"] == 101
    assert report["raw_evidence_modified"] is False
    assert report["parameter_updates_applied"] is False
    assert report["trading_authorized"] is False


@pytest.mark.parametrize(("changes", "reason"), [
    ({"fee": None}, "fee_missing_or_invalid"),
    ({"fill_quantity": 0}, "fill_quantity_must_be_positive"),
    ({"fill_price": float("inf")}, "fill_price_non_finite"),
    ({"fill_timestamp": None}, "fill_timestamp_missing_or_invalid"),
    ({"event_order_id": "other-order"}, "event_order_mismatch"),
    ({"event_timestamp": 1_700_000_000.122}, "fill_event_timestamp_mismatch"),
    ({"evidence_schema_version": 2}, "unsupported_evidence_schema_version"),
    ({"side": "SHORT"}, "side_invalid"),
    ({"symbol": "BTC/USDT"}, "symbol_invalid"),
    ({"symbol": "比特币USDT"}, "symbol_invalid"),
    ({"symbol": "BTCUSDC"}, "fee_quote_asset_unverified"),
    ({"evidence_schema_version": None}, "evidence_schema_version_missing_or_invalid"),
    ({"intent_account_key": "paper-other"}, "intent_account_mismatch"),
    ({"intent_payload_hash": "0" * 64}, "intent_payload_hash_mismatch"),
    ({"intent_schema_version": 3}, "unsupported_intent_schema_version"),
    ({"side": "SELL"}, "intent_order_side_mismatch"),
])
def test_invalid_row_is_rejected_with_reason(changes, reason):
    report = validate_paper_fill_evidence_rows([_row(**changes)])
    assert report["accepted_count"] == 0
    assert report["rejected_count"] == 1
    assert report["rejection_reasons"] == {reason: 1}


@pytest.mark.parametrize(("context_changes", "reason"), [
    ({"market_regime": None}, "market_regime_missing_or_invalid"),
    ({"market_regime_version": None}, "market_regime_version_missing_or_invalid"),
    ({"arrival_mid_price": None}, "arrival_mid_price_missing_or_invalid"),
    ({"decision_timestamp": None}, "decision_timestamp_missing_or_invalid"),
    ({"orderbook_snapshot_timestamp": None}, "orderbook_snapshot_timestamp_missing_or_invalid"),
    ({"orderbook_snapshot_age_ms": None}, "orderbook_snapshot_age_ms_missing_or_invalid"),
    ({"spread_bps": None}, "spread_bps_missing_or_invalid"),
    ({"bid_depth_usdt": None}, "bid_depth_usdt_missing_or_invalid"),
    ({"ask_depth_usdt": None}, "ask_depth_usdt_missing_or_invalid"),
    ({"decision_timestamp_unit": "ms"}, "decision_timestamp_unit_invalid"),
    ({"orderbook_snapshot_timestamp_unit": "s"}, "orderbook_timestamp_unit_invalid"),
    ({"orderbook_snapshot_age_ms": 999}, "orderbook_age_mismatch"),
    ({"decision_context_version": 99}, "unsupported_decision_context_version"),
    ({"decision_context_version": True}, "decision_context_version_missing_or_invalid"),
])
def test_incomplete_or_inconsistent_context_is_rejected(context_changes, reason):
    report = validate_paper_fill_evidence_rows([
        _row_with_context_changes(**context_changes)
    ])
    assert report["accepted_count"] == 0
    assert report["rejection_reasons"] == {reason: 1}


def test_versioned_regime_key_over_80_chars_is_rejected_for_calibrator_compatibility():
    report = validate_paper_fill_evidence_rows([
        _row_with_context_changes(
            market_regime="r" * 40,
            market_regime_version="v" * 40,
        )
    ])
    assert report["accepted_count"] == 0
    assert report["rejection_reasons"] == {
        "calibration_regime_key_too_long": 1
    }


def test_missing_regime_is_never_inferred_or_backfilled():
    report = validate_paper_fill_evidence_rows([
        _row_with_context_changes(market_regime=None)
    ])
    assert report["accepted_count"] == 0
    assert report["rejection_reasons"] == {
        "market_regime_missing_or_invalid": 1
    }


def test_decision_after_fill_is_rejected():
    report = validate_paper_fill_evidence_rows([
        _row_with_context_changes(decision_timestamp=1_700_000_001.0)
    ])
    assert report["rejection_reasons"] == {"decision_after_fill": 1}


def test_decision_context_must_match_hashed_intent():
    context = json.loads(_row()["decision_context_json"])
    context["arrival_mid_price"] = 99.0
    report = validate_paper_fill_evidence_rows([
        _row(decision_context_json=json.dumps(context))
    ])
    assert report["rejection_reasons"] == {
        "decision_context_intent_mismatch": 1
    }


def test_duplicate_json_keys_are_rejected():
    payload = '{"decision_context_version":1,"decision_context_version":1}'
    report = validate_paper_fill_evidence_rows([
        _row(decision_context_json=payload)
    ])
    assert report["rejection_reasons"] == {
        "decision_context_duplicate_key": 1
    }


def test_mixed_valid_and_invalid_rows_return_counts_and_reasons():
    report = validate_paper_fill_evidence_rows([
        _row(),
        _row(event_id="paper-fill-002", fee=None),
        _row(event_id="paper-fill-003", side="HOLD"),
    ])
    assert report["accepted_count"] == 1
    assert report["rejected_count"] == 2
    assert report["rejection_reasons"] == {
        "fee_missing_or_invalid": 1,
        "side_invalid": 1,
    }


def test_duplicate_event_ids_are_rejected_without_hiding_timestamp_collision():
    report = validate_paper_fill_evidence_rows([
        _row(),
        _row(event_id="paper-fill-001"),
    ])
    assert report["accepted_count"] == 1
    assert report["rejection_reasons"] == {"duplicate_event_id": 1}


@pytest.mark.parametrize("reverse", [False, True])
def test_entire_same_millisecond_bucket_is_quarantined_deterministically(reverse):
    # Distinct orders can fill in the same millisecond.
    first = _row()
    second = _row(
        event_id="paper-fill-002",
        order_id="paper-order-002",
        event_order_id="paper-order-002",
    )
    rows = [first, second]
    if reverse:
        rows.reverse()

    report = validate_paper_fill_evidence_rows(rows)

    assert report["accepted_count"] == 0
    assert report["rejected_count"] == 2
    assert report["rejection_reasons"] == {"timestamp_collision_bucket": 2}
    assert {item["event_id"] for item in report["rejected_rows"]} == {
        "paper-fill-001", "paper-fill-002"
    }


def test_same_millisecond_partial_fills_quarantine_the_whole_order_bucket():
    report = validate_paper_fill_evidence_rows([
        _row(),
        _row(event_id="paper-fill-partial-2", fill_quantity=0.25),
    ])
    assert report["accepted_count"] == 0
    assert report["rejected_count"] == 2
    assert report["rejection_reasons"] == {"timestamp_collision_bucket": 2}


def test_close_intent_without_decision_context_has_explicit_reason():
    row = _row(side="SELL", intent_type="CLOSE")
    payload = {
        "intent_type": "CLOSE",
        "symbol": "BTCUSDT",
        "side": "long",
        "quantity": 0.5,
        "reason": "take_profit",
        "position_identity": "position-1",
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, allow_nan=False,
        sort_keys=True, separators=(",", ":"),
    )
    row["intent_type"] = "CLOSE"
    row["intent_payload_json"] = encoded
    row["intent_payload_hash"] = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    row["decision_context_json"] = "{}"

    report = validate_paper_fill_evidence_rows([row])

    assert report["accepted_count"] == 0
    assert report["rejection_reasons"] == {"close_context_missing": 1}


def test_empty_evidence_returns_zero_counts():
    report = validate_paper_fill_evidence_rows([])
    assert report["source_row_count"] == 0
    assert report["accepted_count"] == 0
    assert report["rejected_count"] == 0
    assert report["calibration_samples"] == []


@pytest.mark.parametrize("rows", [None, "not rows"])
def test_invalid_collection_fails_closed(rows):
    with pytest.raises(ValueError):
        validate_paper_fill_evidence_rows(rows)



def _v2_row(**intent_changes):
    row = _row()
    intent = json.loads(row["intent_payload_json"])
    intent.update({
        "target_notional_quote": "50.0",
        "notional_quote_asset": "USDT",
        "notional_reference_price": "100",
        "notional_reference_price_kind": "arrival_mid",
        "notional_reference_timestamp_ms": 1_700_000_000_100,
        "notional_calculation_version": 1,
    })
    intent.update(intent_changes)
    encoded = json.dumps(
        intent, ensure_ascii=False, allow_nan=False,
        sort_keys=True, separators=(",", ":"),
    )
    row["intent_schema_version"] = 2
    row["intent_payload_json"] = encoded
    row["intent_payload_hash"] = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return row


def _verified_metadata():
    return {
        "BTCUSDT": {
            "source": "binance_live_exchange_info_verified",
            "symbol": "BTCUSDT",
            "quoteAsset": "USDT",
            "status": "TRADING",
            "contractType": "PERPETUAL",
        }
    }


def test_v2_notional_is_verified_from_order_quantity_and_trusted_contract_metadata():
    report = validate_paper_fill_evidence_rows(
        [_v2_row()], contract_metadata_by_symbol=_verified_metadata()
    )
    assert report["accepted_count"] == 1
    sample = report["calibration_samples"][0]
    assert sample["notional_tier_status"] == "verified_v2"
    assert sample["target_notional_quote"] == "50.0"
    assert sample["notional_quote_asset"] == "USDT"
    assert sample["notional_reference_price"] == "100"
    assert sample["notional_reference_timestamp_ms"] == 1_700_000_000_100


def test_v2_without_verified_contract_metadata_fails_closed():
    report = validate_paper_fill_evidence_rows([_v2_row()])
    assert report["rejection_reasons"] == {
        "verified_contract_metadata_missing": 1
    }


@pytest.mark.parametrize(("intent_changes", "reason"), [
    ({"target_notional_quote": "49.99"}, "target_notional_calculation_mismatch"),
    ({"notional_reference_price": "99"}, "notional_reference_price_context_mismatch"),
    ({"notional_reference_price_kind": "fill_price"}, "notional_reference_price_kind_invalid"),
    ({"notional_reference_timestamp_ms": 1_700_000_000_099}, "notional_reference_timestamp_context_mismatch"),
    ({"notional_calculation_version": 2}, "unsupported_notional_calculation_version"),
    ({"notional_extra": "unexpected"}, "unknown_notional_field"),
])
def test_v2_invalid_notional_fields_fail_closed(intent_changes, reason):
    report = validate_paper_fill_evidence_rows(
        [_v2_row(**intent_changes)],
        contract_metadata_by_symbol=_verified_metadata(),
    )
    assert report["rejection_reasons"] == {reason: 1}


def test_v2_quote_asset_must_match_verified_binance_metadata():
    metadata = _verified_metadata()
    metadata["BTCUSDT"]["quoteAsset"] = "USDC"
    report = validate_paper_fill_evidence_rows(
        [_v2_row()], contract_metadata_by_symbol=metadata
    )
    assert report["rejection_reasons"] == {
        "verified_contract_metadata_mismatch": 1
    }


def test_v2_unsupported_schema_version_fails_closed():
    row = _v2_row()
    row["intent_schema_version"] = 3
    report = validate_paper_fill_evidence_rows(
        [row], contract_metadata_by_symbol=_verified_metadata()
    )
    assert report["rejection_reasons"] == {
        "unsupported_intent_schema_version": 1
    }
