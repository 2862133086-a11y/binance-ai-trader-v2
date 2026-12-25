"""跨进程归档活动租约与清理互斥测试。"""
import multiprocessing
import time

import pytest

from backend.market_data.archive_activity_guard import (
    activity_lease,
    retention_guard,
)


def _hold_activity(database_path, ready, release):
    with activity_lease(database_path, "worker-backtest", ttl_seconds=30):
        ready.set()
        release.wait(10)


def test_retention_is_blocked_while_activity_lease_is_active(tmp_path):
    database = str(tmp_path / "coordination.sqlite3")
    ready = multiprocessing.Event()
    release = multiprocessing.Event()
    process = multiprocessing.Process(
        target=_hold_activity, args=(database, ready, release),
    )
    process.start()
    try:
        assert ready.wait(5)
        with pytest.raises(RuntimeError, match="活动回测/研究任务"):
            with retention_guard(database):
                pytest.fail("活动任务存在时不应进入清理")
    finally:
        release.set()
        process.join(5)
        if process.is_alive():
            process.terminate()
            process.join(5)
    assert process.exitcode == 0


def test_activity_is_blocked_during_retention_guard(tmp_path):
    database = str(tmp_path / "coordination.sqlite3")
    with retention_guard(database):
        with pytest.raises(RuntimeError, match="正在清理"):
            with activity_lease(database, "research-job"):
                pytest.fail("清理期间不应允许新研究任务")


def test_expired_activity_lease_does_not_block_retention(tmp_path):
    database = str(tmp_path / "coordination.sqlite3")
    import sqlite3
    with sqlite3.connect(database) as db:
        db.execute("""
            CREATE TABLE archive_activity_leases (
                owner TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                task_id TEXT NOT NULL,
                expires_at REAL NOT NULL,
                created_at REAL NOT NULL
            )
        """)
        db.execute(
            "INSERT INTO archive_activity_leases VALUES(?,?,?,?,?)",
            ("stale", "activity", "crashed-worker", time.time() - 1, time.time() - 100),
        )
    with retention_guard(database):
        assert True


def test_invalid_lease_parameters_are_rejected(tmp_path):
    with pytest.raises(ValueError):
        with activity_lease(str(tmp_path / "coordination.sqlite3"), "", ttl_seconds=30):
            pass
