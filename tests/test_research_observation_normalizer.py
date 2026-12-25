import pytest

from backend.market_data.research_observation_normalizer import (
    normalize_research_observation,
)


NOW = 1_800_000_000_000


def _trade(**changes):
    row = {
        "event_time_ms": NOW - 2_000, "observed_at_ms": NOW - 1_000,
        "source_event_id": "123456", "url": "https://www.binance.com/en/trade/BTCUSDT",
        "amount_usd": 250_000, "confidence": 0.99,
        "symbol": "BTCUSDT", "side": "buy",
    }
    row.update(changes)
    return row


def test_large_trade_is_provenance_checked_and_research_only():
    result = normalize_research_observation("binance_agg_trade", _trade(), now_ms=NOW)
    assert result["kind"] == "large_trade"
    assert result["observation_age_ms"] == 1_000
    assert result["research_only"] is True
    assert result["entry_signal"] is False
    assert result["trading_authorized"] is False


def test_liquidation_requires_symbol_side_and_stable_identifier():
    row = _trade(source_event_id="force-123")
    result = normalize_research_observation("binance_force_order", row, now_ms=NOW)
    assert result["kind"] == "liquidation"
    with pytest.raises(ValueError):
        normalize_research_observation(
            "binance_force_order", _trade(side="unknown"), now_ms=NOW
        )


def test_onchain_transfer_requires_chain_and_block_provenance():
    row = {
        "event_time_ms": NOW - 5_000, "observed_at_ms": NOW - 1_000,
        "source_event_id": "0x" + "a" * 64,
        "url": "https://etherscan.io/tx/" + "a" * 64,
        "amount_usd": 1_000_000, "confidence": 0.9,
        "chain": "ethereum", "block_number": 20_000_000,
        "block_hash": "0x" + "b" * 64, "confirmations": 20,
    }
    result = normalize_research_observation(
        "etherscan_transaction", row, now_ms=NOW
    )
    assert result["kind"] == "onchain_transfer"
    assert result["finality_sufficient"] is True
    assert result["trading_authorized"] is False
    unconfirmed = dict(row, confirmations=0, minimum_confirmations=0)
    unconfirmed_result = normalize_research_observation(
        "etherscan_transaction", unconfirmed, now_ms=NOW
    )
    assert unconfirmed_result["finality_sufficient"] is False
    with pytest.raises(ValueError):
        normalize_research_observation(
            "etherscan_transaction", {k: v for k, v in row.items() if k != "block_hash"},
            now_ms=NOW,
        )


@pytest.mark.parametrize("changes", [
    {"url": "https://evil.example/data"},
    {"event_time_ms": NOW + 1},
    {"observed_at_ms": NOW + 1},
    {"amount_usd": float("nan")},
    {"confidence": 1.1},
    {"source_event_id": "not-a-number"},
])
def test_bad_provenance_and_values_fail_closed(changes):
    with pytest.raises(ValueError):
        normalize_research_observation(
            "binance_agg_trade", _trade(**changes), now_ms=NOW
        )


def test_stale_unknown_and_invalid_clock_fail_closed():
    with pytest.raises(ValueError):
        normalize_research_observation(
            "binance_agg_trade", _trade(observed_at_ms=NOW - 90_000_000), now_ms=NOW
        )
    with pytest.raises(ValueError):
        normalize_research_observation("unknown", _trade(), now_ms=NOW)
    with pytest.raises(ValueError):
        normalize_research_observation("binance_agg_trade", _trade(), now_ms=True)
