"""资金费率套利模拟账户的SQLite快照存储。

使用版本号进行乐观并发控制；每次账户变更以单个SQLite事务持久化。
不保存交易所API密钥，也不具备真实下单能力。
"""
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

from backend.security.sqlite_filesystem import assert_local_sqlite_filesystem


class FundingArbitrageAccountStore:
    def __init__(self, database_path, *, timeout_seconds=5.0):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("模拟账户数据库路径无效")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or timeout_seconds <= 0
            or timeout_seconds > 60
        ):
            raise ValueError("SQLite超时参数无效")
        self.database_path = self._prepare_database_path(database_path)
        assert_local_sqlite_filesystem(self.database_path)
        self._lock = threading.RLock()
        self._closed = False
        self._connection = sqlite3.connect(
            self.database_path,
            timeout=float(timeout_seconds),
            isolation_level=None,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        if self.database_path != ":memory:":
            self._enable_wal_with_retry()
        self._connection.execute("PRAGMA synchronous=FULL")
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS funding_arbitrage_paper_accounts (
                account_key TEXT PRIMARY KEY,
                version INTEGER NOT NULL,
                payload_json TEXT NOT NULL,
                updated_at_ms INTEGER NOT NULL
            )
            """
        )

        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS funding_arbitrage_order_states (
                order_key TEXT PRIMARY KEY,
                version INTEGER NOT NULL,
                payload_json TEXT NOT NULL,
                updated_at_ms INTEGER NOT NULL
            )
            """
        )

    @staticmethod
    def _prepare_database_path(database_path):
        """拒绝数据库文件或其现有父目录经过符号链接。"""
        if database_path == ":memory:":
            return ":memory:"
        candidate = Path(database_path).expanduser()
        absolute = Path(os.path.abspath(candidate))
        if absolute.is_symlink():
            raise ValueError("模拟账户数据库不能是符号链接")
        for parent in absolute.parents:
            if parent.is_symlink():
                raise ValueError("模拟账户数据库路径不能经过符号链接目录")
        absolute.parent.mkdir(parents=True, exist_ok=True)
        if absolute.is_symlink() or any(parent.is_symlink() for parent in absolute.parents):
            raise ValueError("模拟账户数据库路径不能经过符号链接")
        return str(absolute)

    def _enable_wal_with_retry(self):
        """WAL 是数据库级设置；并发首次启动时对 SQLITE_BUSY 有界重试。"""
        for attempt in range(20):
            try:
                self._connection.execute("PRAGMA journal_mode=WAL")
                return
            except sqlite3.OperationalError as error:
                message = str(error).lower()
                if "locked" not in message and "busy" not in message:
                    raise
                if attempt == 19:
                    raise
                time.sleep(min(0.025 * (attempt + 1), 0.25))

    @staticmethod
    def _account_key(value):
        return (
            isinstance(value, str)
            and bool(value.strip())
            and len(value.strip()) <= 128
        )

    def _require_open(self):
        if self._closed:
            raise RuntimeError("模拟账户数据库已关闭")

    def load_snapshot(self, account_key):
        if not self._account_key(account_key):
            raise ValueError("模拟账户标识无效")
        with self._lock:
            self._require_open()
            row = self._connection.execute(
                """
                SELECT version, payload_json, updated_at_ms
                FROM funding_arbitrage_paper_accounts
                WHERE account_key=?
                """,
                (account_key.strip(),),
            ).fetchone()
        if row is None:
            return None
        try:
            payload = json.loads(row["payload_json"])
        except (TypeError, ValueError) as exc:
            raise ValueError("模拟账户持久化数据损坏") from exc
        if not isinstance(payload, dict):
            raise ValueError("模拟账户持久化数据格式无效")
        return {
            "account_key": account_key.strip(),
            "version": row["version"],
            "updated_at_ms": row["updated_at_ms"],
            "state": payload,
        }

    def save_snapshot(self, account_key, state, *, expected_version):
        if not self._account_key(account_key):
            raise ValueError("模拟账户标识无效")
        if not isinstance(state, dict):
            raise ValueError("模拟账户快照必须为对象")
        if (
            isinstance(expected_version, bool)
            or not isinstance(expected_version, int)
            or expected_version < 0
        ):
            raise ValueError("模拟账户版本号无效")
        try:
            payload = json.dumps(
                state,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("模拟账户快照不可序列化") from exc

        now_ms = int(time.time() * 1000)
        with self._lock:
            self._require_open()
            connection = self._connection
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    """
                    SELECT version
                    FROM funding_arbitrage_paper_accounts
                    WHERE account_key=?
                    """,
                    (account_key.strip(),),
                ).fetchone()
                if row is None:
                    if expected_version != 0:
                        raise RuntimeError("模拟账户版本冲突：账户快照已被其他进程创建")
                    new_version = 1
                    connection.execute(
                        """
                        INSERT INTO funding_arbitrage_paper_accounts (
                            account_key, version, payload_json, updated_at_ms
                        ) VALUES (?, ?, ?, ?)
                        """,
                        (account_key.strip(), new_version, payload, now_ms),
                    )
                else:
                    if row["version"] != expected_version:
                        raise RuntimeError("模拟账户版本冲突：请重新加载最新账户快照")
                    new_version = row["version"] + 1
                    connection.execute(
                        """
                        UPDATE funding_arbitrage_paper_accounts
                        SET version=?, payload_json=?, updated_at_ms=?
                        WHERE account_key=?
                        """,
                        (new_version, payload, now_ms, account_key.strip()),
                    )
                connection.execute("COMMIT")
                return new_version
            except Exception:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise


    def save_account_and_order_state(
        self,
        account_key,
        account_state,
        *,
        expected_account_version,
        order_key,
        order_state,
        expected_order_version,
    ):
        """在同一SQLite事务中提交模拟账户与对应订单的终态结果。"""
        if not self._account_key(account_key) or not self._account_key(order_key):
            raise ValueError("模拟账户或订单标识无效")
        if not isinstance(account_state, dict) or not isinstance(order_state, dict):
            raise ValueError("账户与订单快照必须为对象")
        for version in (expected_account_version, expected_order_version):
            if isinstance(version, bool) or not isinstance(version, int) or version < 0:
                raise ValueError("账户或订单版本号无效")
        try:
            account_payload = json.dumps(
                account_state, ensure_ascii=False, allow_nan=False,
                sort_keys=True, separators=(",", ":"),
            )
            order_payload = json.dumps(
                order_state, ensure_ascii=False, allow_nan=False,
                sort_keys=True, separators=(",", ":"),
            )
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("账户或订单快照不可序列化") from exc

        now_ms = int(time.time() * 1000)
        account_key = account_key.strip()
        order_key = order_key.strip()
        with self._lock:
            self._require_open()
            connection = self._connection
            connection.execute("BEGIN IMMEDIATE")
            try:
                account_row = connection.execute(
                    "SELECT version FROM funding_arbitrage_paper_accounts WHERE account_key=?",
                    (account_key,),
                ).fetchone()
                order_row = connection.execute(
                    "SELECT version FROM funding_arbitrage_order_states WHERE order_key=?",
                    (order_key,),
                ).fetchone()
                actual_account = account_row["version"] if account_row else 0
                actual_order = order_row["version"] if order_row else 0
                if actual_account != expected_account_version:
                    raise RuntimeError("模拟账户版本冲突：原子结算未提交")
                if actual_order != expected_order_version:
                    raise RuntimeError("模拟订单状态版本冲突：原子结算未提交")

                new_account = actual_account + 1
                new_order = actual_order + 1
                if account_row is None:
                    connection.execute(
                        """INSERT INTO funding_arbitrage_paper_accounts
                        (account_key, version, payload_json, updated_at_ms)
                        VALUES (?, ?, ?, ?)""",
                        (account_key, new_account, account_payload, now_ms),
                    )
                else:
                    connection.execute(
                        """UPDATE funding_arbitrage_paper_accounts
                        SET version=?, payload_json=?, updated_at_ms=?
                        WHERE account_key=?""",
                        (new_account, account_payload, now_ms, account_key),
                    )
                if order_row is None:
                    connection.execute(
                        """INSERT INTO funding_arbitrage_order_states
                        (order_key, version, payload_json, updated_at_ms)
                        VALUES (?, ?, ?, ?)""",
                        (order_key, new_order, order_payload, now_ms),
                    )
                else:
                    connection.execute(
                        """UPDATE funding_arbitrage_order_states
                        SET version=?, payload_json=?, updated_at_ms=?
                        WHERE order_key=?""",
                        (new_order, order_payload, now_ms, order_key),
                    )
                connection.execute("COMMIT")
                return new_account, new_order
            except Exception:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

    def load_order_state(self, order_key):
        if not self._account_key(order_key):
            raise ValueError("模拟订单状态标识无效")
        with self._lock:
            self._require_open()
            row = self._connection.execute(
                """
                SELECT version, payload_json, updated_at_ms
                FROM funding_arbitrage_order_states
                WHERE order_key=?
                """,
                (order_key.strip(),),
            ).fetchone()
        if row is None:
            return None
        try:
            payload = json.loads(row["payload_json"])
        except (TypeError, ValueError) as exc:
            raise ValueError("模拟订单状态持久化数据损坏") from exc
        if not isinstance(payload, dict):
            raise ValueError("模拟订单状态持久化数据格式无效")
        return {
            "order_key": order_key.strip(),
            "version": row["version"],
            "updated_at_ms": row["updated_at_ms"],
            "state": payload,
        }

    def save_order_state(self, order_key, state, *, expected_version):
        if not self._account_key(order_key):
            raise ValueError("模拟订单状态标识无效")
        if not isinstance(state, dict):
            raise ValueError("模拟订单状态快照必须为对象")
        if (
            isinstance(expected_version, bool)
            or not isinstance(expected_version, int)
            or expected_version < 0
        ):
            raise ValueError("模拟订单状态版本号无效")
        try:
            payload = json.dumps(
                state,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("模拟订单状态快照不可序列化") from exc
        now_ms = int(time.time() * 1000)
        with self._lock:
            self._require_open()
            connection = self._connection
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT version FROM funding_arbitrage_order_states WHERE order_key=?",
                    (order_key.strip(),),
                ).fetchone()
                if row is None:
                    if expected_version != 0:
                        raise RuntimeError("模拟订单状态版本冲突：订单快照已被其他进程创建")
                    new_version = 1
                    connection.execute(
                        """
                        INSERT INTO funding_arbitrage_order_states (
                            order_key, version, payload_json, updated_at_ms
                        ) VALUES (?, ?, ?, ?)
                        """,
                        (order_key.strip(), new_version, payload, now_ms),
                    )
                else:
                    if row["version"] != expected_version:
                        raise RuntimeError("模拟订单状态版本冲突：请重新加载最新订单状态")
                    new_version = row["version"] + 1
                    connection.execute(
                        """
                        UPDATE funding_arbitrage_order_states
                        SET version=?, payload_json=?, updated_at_ms=?
                        WHERE order_key=?
                        """,
                        (new_version, payload, now_ms, order_key.strip()),
                    )
                connection.execute("COMMIT")
                return new_version
            except Exception:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

    def __enter__(self):
        with self._lock:
            self._require_open()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
        return False

    def close(self):
        with self._lock:
            if not self._closed:
                self._connection.close()
                self._closed = True
