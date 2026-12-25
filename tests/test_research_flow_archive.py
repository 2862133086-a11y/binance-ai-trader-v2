import pytest

from backend.market_data.archive_activity_guard import activity_lease
from backend.market_data.research_flow_archive import ResearchFlowArchiveStore
from backend.market_data.archive_retention import two_year_cutoff_ms
from backend.market_data.research_flow_sources import (
    normalize_chain_transfer, normalize_wallet_attribution,
)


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
        tmp_path / "flows.sqlite3", activity_lock_database=tmp_path / "activity.sqlite3", clock_ms=lambda: 1_800_000_000_200,
    )
    record = _record()
    assert store.append(record)["status"] == "inserted"
    assert store.append(record)["status"] == "duplicate"
    assert store.query(record_type="onchain_transfer")[0]["amount"] == "1"
    assert "NEVER_STORE" not in store.query()[0]["source_url"]
    assert store.verify_integrity()["valid"] is True


def test_research_flow_archive_preserves_provider_revisions(tmp_path):
    store = ResearchFlowArchiveStore(
        tmp_path / "flows.sqlite3", activity_lock_database=tmp_path / "activity.sqlite3", clock_ms=lambda: 1_800_000_000_200,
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
        tmp_path / "flows.sqlite3", activity_lock_database=tmp_path / "activity.sqlite3", clock_ms=lambda: 1_800_000_000_200,
    )
    record = _record()
    with pytest.raises(ValueError, match="research-only"):
        store.append(dict(record, trading_authorized=True))
    with pytest.raises(ValueError, match="future-dated"):
        store.append(dict(record, observed_at_ms=1_800_000_010_000))
    with pytest.raises(ValueError, match="secret-like"):
        store.append(dict(record, api_key="do-not-store"))



def test_wallet_attribution_versions_are_archived_without_promoting_labels_to_facts(tmp_path):
    store = ResearchFlowArchiveStore(
        tmp_path / "flows.sqlite3", clock_ms=lambda: 1_800_000_000_200,
    )
    label = normalize_wallet_attribution(
        provider_id="whale_alert", address="0x" + "1" * 40,
        label="Example Custodian", category="custodian", confidence=0.75,
        label_as_of_ms=1_800_000_000_000, observed_at_ms=1_800_000_000_100,
        source_url="https://leviathan.whale-alert.io/v1/status?api_key=SECRET",
    )
    assert label["attribution_is_fact"] is False
    assert store.append(label)["status"] == "inserted"
    assert "SECRET" not in store.query()[0]["source_url"]
    assert store.verify_integrity()["valid"] is True


def test_archive_query_filters_by_event_time_range(tmp_path):
    store = ResearchFlowArchiveStore(
        tmp_path / "flows.sqlite3", clock_ms=lambda: 1_800_000_000_200,
    )
    store.append(_record())
    assert len(store.query(start_time_ms=1_800_000_000_000,
                           end_time_ms=1_800_000_000_000)) == 1
    assert store.query(start_time_ms=1_800_000_000_101) == []



def test_pruning_obeys_two_year_retention_and_waits_for_active_research(tmp_path):
    now = 1_800_000_000_200
    store = ResearchFlowArchiveStore(
        tmp_path / "flows.sqlite3",
        activity_lock_database=tmp_path / "activity.sqlite3",
        clock_ms=lambda: now,
    )
    old_time = two_year_cutoff_ms(now) - 1_000
    old = normalize_chain_transfer(
        "etherscan_v2",
        {"tx_hash": "0x" + "c" * 64, "chain": "ethereum",
         "asset_symbol": "USDT", "from_address": "0x" + "1" * 40,
         "to_address": "0x" + "2" * 40, "amount": "1000000",
         "token_decimals": 6, "amount_is_base_units": True,
         "block_height": 100, "block_hash": "0x" + "d" * 64,
         "block_time_ms": old_time, "confirmations": 12},
        source_url="https://api.etherscan.io/v2/api",
        observed_at_ms=old_time + 100,
    )
    store.append(old)
    with activity_lease(tmp_path / "activity.sqlite3", "active-backtest"):
        with pytest.raises(RuntimeError, match="活动回测/研究任务"):
            store.prune_before()
    assert store.prune_before() == 1
    assert store.query() == []



def test_research_flow_archive_prunes_by_event_time_cutoff(tmp_path):
    store = ResearchFlowArchiveStore(
        tmp_path / "flows.sqlite3",
        activity_lock_database=tmp_path / "activity.sqlite3",
        clock_ms=lambda: 1_800_000_000_200,
    )
    store.append(_record())
    assert store.prune_before(1_800_000_000_001) == 1
    assert store.query() == []
    assert store.verify_integrity()["valid"] is True
