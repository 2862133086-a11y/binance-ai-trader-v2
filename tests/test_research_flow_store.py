import pytest

from backend.market_data.research_flow_sources import (
    normalize_liquidation_event, normalize_wallet_attribution,
)
from backend.market_data.research_flow_store import ResearchFlowObservationStore


def _record():
    return normalize_liquidation_event(
        {"o": {"s": "BTCUSDT", "S": "SELL", "z": "0.5",
               "ap": "50000", "T": 1_800_000_000_000}},
        source_url="https://fstream.binance.com/ws/!forceOrder@arr",
        observed_at_ms=1_800_000_000_100,
    )


def test_append_only_store_is_idempotent_and_research_only(tmp_path):
    store = ResearchFlowObservationStore(tmp_path / "flows.sqlite3")
    record = _record()
    assert store.append(record)["status"] == "stored"
    duplicate = store.append(record)
    assert duplicate["status"] == "duplicate"
    assert duplicate["idempotent"] is True
    rows = store.query(record_type="liquidation_snapshot")
    assert rows == [record]
    assert rows[0]["trading_authorized"] is False


def test_store_rejects_conflicting_replay_and_authorizing_records(tmp_path):
    store = ResearchFlowObservationStore(tmp_path / "flows.sqlite3")
    record = _record()
    store.append(record)
    conflict = dict(record, observed_at_ms=record["observed_at_ms"] + 1)
    with pytest.raises(ValueError, match="conflicts"):
        store.append(conflict)
    unsafe = dict(record, trading_authorized=True)
    with pytest.raises(ValueError, match="research-only"):
        store.append(unsafe)


def test_store_records_are_immutable_and_query_is_bounded(tmp_path):
    store = ResearchFlowObservationStore(tmp_path / "flows.sqlite3")
    store.append(_record())
    with store._connect() as db:
        with pytest.raises(Exception, match="immutable"):
            db.execute(
                "UPDATE research_flow_observations SET payload_json='{}'"
            )
        with pytest.raises(Exception, match="immutable"):
            db.execute("DELETE FROM research_flow_observations")
    with pytest.raises(ValueError, match="limit"):
        store.query(limit=5001)



def test_wallet_attribution_can_be_persisted_with_provider_provenance(tmp_path):
    store = ResearchFlowObservationStore(tmp_path / "flows.sqlite3")
    record = normalize_wallet_attribution(
        provider_id="whale_alert", address="0x" + "1" * 40,
        label="Example Exchange", category="exchange", confidence=0.8,
        label_as_of_ms=1_800_000_000_000,
        observed_at_ms=1_800_000_000_100,
        source_url="https://leviathan.whale-alert.io/v1/status",
    )
    assert store.append(record)["status"] == "stored"
    loaded = store.query(record_type="wallet_attribution")
    assert loaded[0]["attribution_is_fact"] is False
    assert loaded[0]["requires_cross_source_confirmation"] is True
