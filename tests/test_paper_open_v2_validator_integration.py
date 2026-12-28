"""Cross-layer tests for Paper OPEN v2 production and evidence validation."""

import hashlib
import json

from backend.backtest.paper_fill_evidence_validator import (
    validate_paper_fill_evidence_rows,
)
from backend.trading.paper_trading_service import (
    _build_open_v2_notional_evidence,
)


def test_produced_open_v2_intent_is_accepted_by_fill_evidence_validator():
    decision_context = {
        "decision_context_version": 1,
        "decision_timestamp": 1_700_000_000.1,
        "decision_timestamp_unit": "s",
        "arrival_mid_price": 100.0,
        "market_regime": "normal",
        "market_regime_version": "regime-v2",
        "orderbook_snapshot_timestamp": 1_700_000_000_000,
        "orderbook_snapshot_timestamp_unit": "ms",
        "orderbook_snapshot_age_ms": 100,
        "spread_bps": 2.5,
        "bid_depth_usdt": 12_000.0,
        "ask_depth_usdt": 15_000.0,
    }
    verified_metadata = {
        "status": "success",
        "symbol": "BTCUSDT",
        "data": [{
            "source": "binance_live_exchange_info_verified",
            "symbol": "BTCUSDT",
            "quoteAsset": "USDT",
            "status": "TRADING",
            "contractType": "PERPETUAL",
            "verified_at_ms": 1_700_000_000_050,
        }],
    }

    produced_fields = _build_open_v2_notional_evidence(
        "BTCUSDT",
        0.5,
        decision_context,
        lambda symbol: verified_metadata if symbol == "BTCUSDT" else None,
        max_book_age_ms=5_000,
    )
    intent_payload = {
        **decision_context,
        "intent_type": "OPEN",
        "symbol": "BTCUSDT",
        "side": "long",
        "quantity": 0.5,
        **{
            key: value
            for key, value in produced_fields.items()
            if key != "intent_schema_version"
        },
    }
    encoded_intent = json.dumps(
        intent_payload,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    row = {
        "event_id": "paper-open-v2-fill-001",
        "order_id": "paper-open-v2-order-001",
        "event_order_id": "paper-open-v2-order-001",
        "event_timestamp": 1_700_000_000.123,
        "account_key": "paper-main",
        "intent_account_key": "paper-main",
        "intent_schema_version": produced_fields["intent_schema_version"],
        "intent_type": "OPEN",
        "intent_payload_json": encoded_intent,
        "intent_payload_hash": hashlib.sha256(
            encoded_intent.encode("utf-8")
        ).hexdigest(),
        "symbol": "BTCUSDT",
        "side": "BUY",
        "order_quantity": 0.5,
        "fill_quantity": 0.25,
        "fill_price": 100.2,
        "fee": 0.02505,
        "fill_timestamp": 1_700_000_000.123,
        "evidence_schema_version": 1,
        "decision_context_json": json.dumps(
            decision_context,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ),
    }

    report = validate_paper_fill_evidence_rows(
        [row],
        contract_metadata_by_symbol={"BTCUSDT": verified_metadata["data"][0]},
    )

    assert report["accepted_count"] == 1
    assert report["rejected_count"] == 0
    sample = report["calibration_samples"][0]
    assert sample["notional_tier_status"] == "verified_v2"
    assert sample["target_notional_quote"] == "50"
    assert sample["notional_quote_asset"] == "USDT"
    assert sample["notional_reference_price"] == "100"
    assert sample["notional_reference_timestamp_ms"] == 1_700_000_000_100
    assert report["raw_evidence_modified"] is False
    assert report["parameter_updates_applied"] is False
    assert report["trading_authorized"] is False
