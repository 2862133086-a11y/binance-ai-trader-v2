import pytest

from backend.market_data.research_flow_sources import (
    normalize_chain_transfer, normalize_liquidation_event, normalize_onchain_metric,
    normalize_wallet_attribution, source_catalog,
)


def test_source_catalog_exposes_coverage_and_api_key_caveats():
    catalog = source_catalog()
    assert catalog["binance_futures_force_order"]["coverage"].startswith("best_effort")
    assert catalog["etherscan_v2"]["api_key_required"] is True
    assert catalog["tronscan"]["domain"] == "apilist.tronscanapi.com"
    assert catalog["whale_alert"]["domain"] == "leviathan.whale-alert.io"
    assert catalog["whale_alert"]["trust"] == "commercial_attribution_aggregator"


def test_chain_transfer_is_provisional_until_confirmations_and_never_infers_intent():
    record = normalize_chain_transfer(
        "etherscan_v2",
        {"tx_hash": "0x" + "a" * 64, "chain": "ethereum",
         "asset_symbol": "USDT", "from_address": "0x" + "1" * 40,
         "to_address": "0x" + "2" * 40, "amount": "125000000",
         "token_decimals": 6, "amount_is_base_units": True, "block_height": 100,
         "block_hash": "0x" + "b" * 64, "transfer_index": 2,
         "block_time_ms": 1_800_000_000_000, "confirmations": 3,
         "direction": "transfer"},
        source_url="https://api.etherscan.io/v2/api?apikey=DO_NOT_STORE", observed_at_ms=1_800_000_000_100,
    )
    assert record["finality_status"] == "provisional"
    assert record["amount"] == "125"
    assert record["raw_amount"] == "125000000"
    assert record["source_url"] == "https://api.etherscan.io/v2/api"
    assert record["block_hash"] == "0x" + "b" * 64
    assert record["transfer_index"] == 2
    assert record["address_intent_inferred"] is False
    assert record["trading_authorized"] is False
    finalized_payload = {
        "tx_hash": "0x" + "c" * 64, "chain": "ethereum",
        "asset_symbol": "USDT", "from_address": "0x" + "1" * 40,
        "to_address": "0x" + "2" * 40, "amount": "125000000",
        "token_decimals": 6, "amount_is_base_units": True, "block_height": 100,
        "block_hash": "0x" + "d" * 64, "block_time_ms": 1_800_000_000_000,
        "confirmations": 12,
    }
    finalized = normalize_chain_transfer(
        "etherscan_v2", finalized_payload,
        source_url="https://api.etherscan.io/v2/api", observed_at_ms=1_800_000_000_100,
    )
    assert finalized["finality_status"] == "finalized"
    with pytest.raises(TypeError):
        normalize_chain_transfer(
            "etherscan_v2", finalized_payload,
            source_url="https://api.etherscan.io/v2/api",
            observed_at_ms=1_800_000_000_100, minimum_confirmations=1,
        )


def test_chain_transfer_rejects_bad_provenance_and_invalid_amount():
    payload = {"tx_hash": "x", "chain": "ethereum", "asset_symbol": "ETH",
               "from_address": "0x" + "1" * 40, "to_address": "0x" + "2" * 40,
               "amount": "0", "block_height": 1, "block_time_ms": 100,
               "confirmations": 1}
    with pytest.raises(ValueError):
        normalize_chain_transfer("etherscan_v2", payload,
            source_url="https://evil.example/tx", observed_at_ms=200)
    with pytest.raises(ValueError):
        normalize_chain_transfer("etherscan_v2", payload,
            source_url="https://user:secret@api.etherscan.io/v2/api",
            observed_at_ms=200)
    payload["tx_hash"] = "0x" + "a" * 64
    with pytest.raises(ValueError):
        normalize_chain_transfer("etherscan_v2", payload,
            source_url="https://api.etherscan.io/v2/api", observed_at_ms=200)


def test_wallet_labels_require_fresh_provider_attribution_and_are_not_facts():
    record = normalize_wallet_attribution(
        provider_id="whale_alert", address="0x" + "1" * 40,
        label="Example Exchange", category="exchange", confidence=0.8,
        label_as_of_ms=1_800_000_000_000, observed_at_ms=1_800_000_000_100,
        source_url="https://leviathan.whale-alert.io/v1/status",
    )
    assert record["attribution_is_fact"] is False
    assert record["requires_cross_source_confirmation"] is True
    with pytest.raises(ValueError, match="stale"):
        normalize_wallet_attribution(
            provider_id="whale_alert", address="0x" + "1" * 40,
            label="Old Exchange", category="exchange", confidence=0.8,
            label_as_of_ms=1_700_000_000_000, observed_at_ms=1_800_000_000_000,
            source_url="https://leviathan.whale-alert.io/v1/status",
        )


def test_binance_liquidation_snapshot_is_not_mislabeled_as_complete_tape():
    record = normalize_liquidation_event(
        {"o": {"s": "BTCUSDT", "S": "SELL", "z": "0.5",
               "ap": "50000", "T": 1_800_000_000_000}},
        source_url="https://fstream.binance.com/ws/!forceOrder@arr",
        observed_at_ms=1_800_000_000_100,
    )
    assert record["notional_quote"] == "25000.0"
    assert "not_complete_tape" in record["coverage"]
    assert record["research_only"] is True


def test_liquidation_rejects_stale_records():
    with pytest.raises(ValueError, match="stale"):
        normalize_liquidation_event(
            {"o": {"s": "BTCUSDT", "S": "BUY", "z": "1",
                   "ap": "50000", "T": 1_700_000_000_000}},
            source_url="https://fstream.binance.com/ws/!forceOrder@arr",
            observed_at_ms=1_800_000_000_000,
        )



def test_glassnode_metric_preserves_period_revision_and_provider_caveat():
    record = normalize_onchain_metric(
        source_id="glassnode", metric="exchange_netflow", asset="BTC",
        value="-123.4", unit="BTC", period_start_ms=1_800_000_000_000,
        period_end_ms=1_800_000_060_000, observed_at_ms=1_800_000_060_100,
        source_url="https://api.glassnode.com/v1/metrics/transactions/transfers_volume_exchanges_net",
        revision=2,
    )
    assert record["value"] == "-123.4"
    assert record["may_be_revised"] is True
    assert record["revision"] == 2
    assert record["trading_authorized"] is False



def test_large_erc20_base_units_keep_full_decimal_precision():
    raw = "123456789012345678901234567890123456789012345678901234567890"
    record = normalize_chain_transfer(
        "etherscan_v2",
        {"tx_hash": "0x" + "e" * 64, "chain": "ethereum",
         "asset_symbol": "USDT", "from_address": "0x" + "1" * 40,
         "to_address": "0x" + "2" * 40, "amount": raw,
         "token_decimals": 18, "amount_is_base_units": True,
         "block_height": 100, "block_hash": "0x" + "f" * 64,
         "block_time_ms": 1_800_000_000_000, "confirmations": 12},
        source_url="https://api.etherscan.io/v2/api",
        observed_at_ms=1_800_000_000_100,
    )
    assert record["amount"] == "123456789012345678901234567890123456789012.345678901234567890"
