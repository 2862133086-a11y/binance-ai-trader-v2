import pytest

from backend.market_data.research_flow_archive import ResearchFlowArchiveStore
from backend.market_data.research_flow_sources import normalize_chain_transfer


def _record():
    return normalize_chain_transfer(
        "etherscan_v2",
        {"tx_hash": "0x" + "a" * 64, "chain": "ethereum",
         "asset_symbol": "USDT", "from_address": "0x" + "1" * 40,
         "to_address": "0x" + "2" * 40, "amount": "1000000",
         "token_decimals": 6, "amount_is_base_units": True,
         "block_height": 100, "block_hash": "0x" + "b" * 64,
         "block_time_ms": 1_800_000_000_000, "confirmations": 12},
        source_url="https://api.etherscan.io/v2/api?apikey=NEVER_STORE",
        observed_at_ms=1_800_000_000_100,
    )


def test_research_flow_archive_is_append_only_idempotent_and_research_only(tmp_path):
    store = ResearchFlowArchiveStore(
        tmp_path / "flows.sqlite3", clock_ms=lambda: 1_800_000_000_200,
    )
    record = _record()
    assert store.append(record)["status"] == "inserted"
    assert store.append(record)["status"] == "duplicate"
    assert store.query(record_type="onchain_transfer")[0]["amount"] == "1"
    assert "NEVER_STORE" not in store.query()[0]["source_url"]
    assert store.verify_integrity()["valid"] is True


def test_research_flow_archive_preserves_provider_revisions(tmp_path):
    store = ResearchFlowArchiveStore(
        tmp_path / "flows.sqlite3", clock_ms=lambda: 1_800_000_000_200,
    )
    record = _record()
    store.append(record)
    revised = dict(record, observed_at_ms=1_800_000_000_150, confirmations=20,
                   finality_status="finalized")
    assert revised["record_id"] == record["record_id"]
    assert store.append(revised)["status"] == "inserted"
    assert len(store.query()) == 2


def test_research_flow_archive_rejects_nonresearch_and_future_records(tmp_path):
    store = ResearchFlowArchiveStore(
        tmp_path / "flows.sqlite3", clock_ms=lambda: 1_800_000_000_200,
    )
    record = _record()
    with pytest.raises(ValueError, match="research-only"):
        store.append(dict(record, trading_authorized=True))
    with pytest.raises(ValueError, match="future-dated"):
        store.append(dict(record, observed_at_ms=1_800_000_010_000))
