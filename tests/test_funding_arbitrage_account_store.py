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


def test_account_store_rejects_symlink_database_and_parent(tmp_path):
    real_database = tmp_path / "real.sqlite3"
    FundingArbitrageAccountStore(str(real_database)).close()

    database_link = tmp_path / "database-link.sqlite3"
    database_link.symlink_to(real_database)
    with pytest.raises(ValueError, match="符号链接"):
        FundingArbitrageAccountStore(str(database_link))

    real_directory = tmp_path / "real-directory"
    real_directory.mkdir()
    directory_link = tmp_path / "directory-link"
    directory_link.symlink_to(real_directory, target_is_directory=True)
    with pytest.raises(ValueError, match="符号链接目录"):
        FundingArbitrageAccountStore(str(directory_link / "paper.sqlite3"))


def test_account_store_initializes_wal_only_for_file_database(tmp_path):
    path = str(tmp_path / "wal.sqlite3")
    with FundingArbitrageAccountStore(path) as store:
        mode = store._connection.execute("PRAGMA journal_mode").fetchone()[0]
        assert mode.lower() == "wal"

    memory = FundingArbitrageAccountStore(":memory:")
    try:
        mode = memory._connection.execute("PRAGMA journal_mode").fetchone()[0]
        assert mode.lower() == "memory"
    finally:
        memory.close()
