import pytest

from backend.trading.funding_arbitrage_account_store import (
    FundingArbitrageAccountStore,
)


def test_account_store_round_trips_versioned_snapshots(tmp_path):
    path = str(tmp_path / "paper.sqlite3")
    with FundingArbitrageAccountStore(path) as store:
        assert store.load_snapshot("paper") is None
        version = store.save_snapshot(
            "paper",
            {"balance": 200.0, "position": None},
            expected_version=0,
        )
        assert version == 1
        loaded = store.load_snapshot("paper")
        assert loaded["version"] == 1
        assert loaded["state"] == {"balance": 200.0, "position": None}

        version = store.save_snapshot(
            "paper",
            {"balance": 199.0, "position": {"symbol": "BTCUSDT"}},
            expected_version=1,
        )
        assert version == 2
        assert store.load_snapshot("paper")["state"]["balance"] == 199.0


def test_account_store_rejects_stale_versions_and_invalid_json():
    store = FundingArbitrageAccountStore(":memory:")
    try:
        store.save_snapshot("paper", {"balance": 200.0}, expected_version=0)
        with pytest.raises(RuntimeError, match="版本冲突"):
            store.save_snapshot("paper", {"balance": 190.0}, expected_version=0)
        with pytest.raises(ValueError, match="不可序列化"):
            store.save_snapshot("paper", {"balance": float("nan")}, expected_version=1)
    finally:
        store.close()


def test_account_store_rejects_invalid_account_keys_and_closed_access():
    store = FundingArbitrageAccountStore(":memory:")
    store.close()
    with pytest.raises(ValueError, match="账户标识"):
        store.load_snapshot("")
    with pytest.raises(RuntimeError, match="已关闭"):
        store.load_snapshot("paper")
