"""跨进程协调历史归档任务与保留期清理。

所有回测/研究读取任务必须在访问归档数据前取得 activity_lease；
保留期清理必须持有 retention_guard。两者共享同一个本地 SQLite 协调库。
该机制面向单机本地文件系统，不是跨主机分布式锁。
"""
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


_DEFAULT_TTL_SECONDS = 120
_MIN_TTL_SECONDS = 15
DEFAULT_ACTIVITY_LOCK_DATABASE = os.environ.get(
    "ARCHIVE_ACTIVITY_LOCK_DATABASE", "data/archive_activity.sqlite3",
)


def _connect(database_path):
    path = Path(database_path).expanduser()
    if not str(database_path).strip():
        raise ValueError("协调数据库路径不能为空")
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), timeout=10, isolation_level=None)
    db.execute("PRAGMA busy_timeout=10000")
    db.execute("""
        CREATE TABLE IF NOT EXISTS archive_activity_leases (
            owner TEXT PRIMARY KEY,
            kind TEXT NOT NULL CHECK(kind IN ('activity', 'retention')),
            task_id TEXT NOT NULL,
            expires_at REAL NOT NULL,
            created_at REAL NOT NULL
        )
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS idx_archive_activity_expiry
        ON archive_activity_leases(expires_at)
    """)
    return db


def _validate(database_path, task_id, ttl_seconds):
    if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
        raise ValueError("必须提供协调数据库路径")
    if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 200:
        raise ValueError("task_id必须是1到200字符")
    if (
        isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int)
        or ttl_seconds < _MIN_TTL_SECONDS or ttl_seconds > 3600
    ):
        raise ValueError("ttl_seconds必须在15到3600之间")


def _register(database_path, kind, task_id, ttl_seconds):
    owner = uuid.uuid4().hex
    now = time.time()
    db = _connect(database_path)
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM archive_activity_leases WHERE expires_at <= ?", (now,))
        maintenance = db.execute(
            "SELECT 1 FROM archive_activity_leases WHERE kind='retention' LIMIT 1"
        ).fetchone()
        if kind == "activity" and maintenance:
            raise RuntimeError("历史数据正在清理，拒绝启动回测/研究任务")
        if kind == "retention":
            active = db.execute(
                "SELECT task_id FROM archive_activity_leases WHERE kind='activity' LIMIT 1"
            ).fetchone()
            if active:
                raise RuntimeError(f"存在活动回测/研究任务({active[0]})，已阻止历史数据清理")
            if maintenance:
                raise RuntimeError("另一个历史数据清理任务正在运行")
        db.execute(
            "INSERT INTO archive_activity_leases(owner,kind,task_id,expires_at,created_at) "
            "VALUES(?,?,?,?,?)",
            (owner, kind, task_id.strip(), now + ttl_seconds, now),
        )
        db.execute("COMMIT")
        return owner
    except Exception:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    finally:
        db.close()


def _heartbeat(database_path, owner, ttl_seconds):
    db = _connect(database_path)
    try:
        now = time.time()
        cursor = db.execute(
            "UPDATE archive_activity_leases SET expires_at=? "
            "WHERE owner=? AND expires_at>?",
            (now + ttl_seconds, owner, now),
        )
        return cursor.rowcount == 1
    finally:
        db.close()


def _release(database_path, owner):
    db = _connect(database_path)
    try:
        db.execute("DELETE FROM archive_activity_leases WHERE owner=?", (owner,))
    finally:
        db.close()


@contextmanager
def activity_lease(database_path, task_id, *, ttl_seconds=_DEFAULT_TTL_SECONDS):
    """保护一个正在读取/使用历史归档的回测或研究任务。"""
    _validate(database_path, task_id, ttl_seconds)
    owner = _register(database_path, "activity", task_id, ttl_seconds)
    stopped = threading.Event()
    lost = threading.Event()

    def renew():
        while not stopped.wait(max(5, ttl_seconds // 3)):
            try:
                if not _heartbeat(database_path, owner, ttl_seconds):
                    lost.set()
                    return
            except sqlite3.Error:
                lost.set()
                return

    thread = threading.Thread(
        target=renew, name="archive-activity-lease", daemon=True,
    )
    thread.start()
    try:
        yield owner
        if lost.is_set():
            raise RuntimeError("历史数据活动租约丢失，任务结果不得视为有效")
    finally:
        stopped.set()
        thread.join(timeout=5)
        _release(database_path, owner)


@contextmanager
def retention_guard(database_path, *, task_id="archive-retention", ttl_seconds=600):
    """独占历史清理窗口；存在活动回测/研究任务时立即拒绝清理。"""
    _validate(database_path, task_id, ttl_seconds)
    owner = _register(database_path, "retention", task_id, ttl_seconds)
    stopped = threading.Event()
    lost = threading.Event()

    def renew():
        while not stopped.wait(max(5, ttl_seconds // 3)):
            try:
                if not _heartbeat(database_path, owner, ttl_seconds):
                    lost.set()
                    return
            except sqlite3.Error:
                lost.set()
                return

    thread = threading.Thread(
        target=renew, name="archive-retention-lease", daemon=True,
    )
    thread.start()
    try:
        yield owner
        if lost.is_set():
            raise RuntimeError("历史清理租约丢失，清理结果需要人工核验")
    finally:
        stopped.set()
        thread.join(timeout=5)
        _release(database_path, owner)
