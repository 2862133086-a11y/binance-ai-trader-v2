"""持久化 AI 研究任务队列；不含交易执行能力。"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from contextlib import contextmanager
import json
import secrets
import sqlite3
import time
from typing import Any

from backend.ai.sanitizer import build_safe_research_prompt


@dataclass(frozen=True)
class ResearchTask:
    task_id: str
    prompt: str
    status: str
    attempts: int
    lease_token: str | None = None
    lease_until: float | None = None
    worker_id: str | None = None
    result: dict[str, Any] | None = None
    error: str | None = None


class ResearchTaskQueue:
    """SQLite持久化、幂等入队、租约领取和有限重试。

    队列只保存研究提示词与文本结果。调用者必须先完成数据脱敏，
    且只能把结果送入人工审核流程；本类不接触交易接口或密钥。
    """

    def __init__(
        self,
        database: str,
        *,
        max_prompt_characters: int = 20000,
        max_result_characters: int = 20000,
        busy_timeout_ms: int = 5000,
    ):
        if not isinstance(database, str) or not database:
            raise ValueError("database必须是非空路径")
        if not 1 <= max_prompt_characters <= 100000:
            raise ValueError("max_prompt_characters超出范围")
        if not 1 <= max_result_characters <= 100000:
            raise ValueError("max_result_characters超出范围")
        if not 1 <= busy_timeout_ms <= 30000:
            raise ValueError("busy_timeout_ms超出范围")
        self.database = database
        self.max_prompt_characters = max_prompt_characters
        self.max_result_characters = max_result_characters
        self.busy_timeout_ms = busy_timeout_ms
        self._initialize()

    def _connect(self):
        connection = sqlite3.connect(
            self.database, timeout=self.busy_timeout_ms / 1000
        )
        connection.row_factory = sqlite3.Row
        connection.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self):
        with self._connection() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS ai_research_tasks (
                    task_id TEXT PRIMARY KEY,
                    prompt TEXT NOT NULL,
                    prompt_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (
                        status IN ('pending', 'running', 'succeeded', 'failed')
                    ),
                    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
                    max_attempts INTEGER NOT NULL CHECK (max_attempts BETWEEN 1 AND 10),
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    lease_token TEXT,
                    lease_until REAL,
                    worker_id TEXT,
                    result_json TEXT,
                    error TEXT
                )
            """)
            columns = {
                row["name"] for row in connection.execute(
                    "PRAGMA table_info(ai_research_tasks)"
                ).fetchall()
            }
            if "worker_id" not in columns:
                connection.execute("ALTER TABLE ai_research_tasks ADD COLUMN worker_id TEXT")
            connection.execute("""
                CREATE INDEX IF NOT EXISTS idx_ai_research_tasks_claim
                ON ai_research_tasks(status, created_at)
            """)

    @staticmethod
    def _task(row):
        if row is None:
            return None
        try:
            result = json.loads(row["result_json"]) if row["result_json"] else None
        except (TypeError, ValueError):
            result = None
        return ResearchTask(
            task_id=row["task_id"],
            prompt=row["prompt"],
            status=row["status"],
            attempts=row["attempts"],
            lease_token=row["lease_token"],
            lease_until=row["lease_until"],
            worker_id=row["worker_id"],
            result=result,
            error=row["error"],
        )

    def enqueue(
        self,
        prompt: str,
        *,
        task_id: str,
        now: float | None = None,
        max_attempts: int = 3,
    ) -> ResearchTask:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt必须是非空字符串")
        if len(prompt) > self.max_prompt_characters:
            raise ValueError("prompt超过长度限制")
        if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 128:
            raise ValueError("task_id无效")
        if not 1 <= max_attempts <= 10:
            raise ValueError("max_attempts必须在1到10之间")
        timestamp = time.time() if now is None else float(now)
        digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                INSERT OR IGNORE INTO ai_research_tasks
                (task_id, prompt, prompt_sha256, status, attempts, max_attempts,
                 created_at, updated_at)
                VALUES (?, ?, ?, 'pending', 0, ?, ?, ?)
                """,
                (task_id, prompt, digest, max_attempts, timestamp, timestamp),
            )
            row = connection.execute(
                "SELECT * FROM ai_research_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            if row["prompt_sha256"] != digest:
                raise ValueError("task_id已被不同提示词占用")
            return self._task(row)

    def enqueue_research(
        self,
        question: str,
        evidence: dict[str, Any],
        *,
        task_id: str,
        now: float | None = None,
        max_attempts: int = 3,
    ) -> ResearchTask:
        """先做白名单脱敏，再将研究任务持久化。"""
        prompt = build_safe_research_prompt(question, evidence)
        return self.enqueue(
            prompt, task_id=task_id, now=now, max_attempts=max_attempts
        )

    def claim(
        self,
        *,
        worker_id: str,
        now: float | None = None,
        lease_seconds: int = 60,
    ) -> ResearchTask | None:
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ValueError("worker_id必须是非空字符串")
        if not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds超出范围")
        timestamp = time.time() if now is None else float(now)
        token = secrets.token_urlsafe(24)
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            # 过期任务回到pending；耗尽次数的任务进入failed。
            connection.execute(
                """
                UPDATE ai_research_tasks
                SET status = CASE WHEN attempts >= max_attempts THEN 'failed'
                                  ELSE 'pending' END,
                    lease_token = NULL, lease_until = NULL, worker_id = NULL,
                    updated_at = ?
                WHERE status = 'running' AND lease_until <= ?
                """,
                (timestamp, timestamp),
            )
            row = connection.execute(
                """
                SELECT * FROM ai_research_tasks
                WHERE status = 'pending' AND attempts < max_attempts
                ORDER BY created_at, task_id LIMIT 1
                """
            ).fetchone()
            if row is None:
                return None
            updated = connection.execute(
                """
                UPDATE ai_research_tasks
                SET status = 'running', attempts = attempts + 1,
                    lease_token = ?, lease_until = ?, worker_id = ?, updated_at = ?
                WHERE task_id = ? AND status = 'pending'
                """,
                (token, timestamp + lease_seconds, worker_id, timestamp, row["task_id"]),
            )
            if updated.rowcount != 1:
                return None
            claimed = connection.execute(
                "SELECT * FROM ai_research_tasks WHERE task_id = ?",
                (row["task_id"],),
            ).fetchone()
            return self._task(claimed)

    def complete(
        self,
        task_id: str,
        lease_token: str,
        result: dict[str, Any],
        *,
        now: float | None = None,
    ) -> bool:
        if not isinstance(result, dict):
            raise ValueError("result必须是对象")
        if result.get("trading_authorized") is not False:
            raise ValueError("研究结果必须显式声明trading_authorized=false")
        if result.get("research_only") is not True:
            raise ValueError("研究结果必须显式声明research_only=true")
        text = result.get("text")
        if not isinstance(text, str) or len(text) > self.max_result_characters:
            raise ValueError("研究结果文本无效或超过长度限制")
        encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        timestamp = time.time() if now is None else float(now)
        with self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE ai_research_tasks
                SET status = 'succeeded', result_json = ?, error = NULL,
                    lease_token = NULL, lease_until = NULL, worker_id = NULL, updated_at = ?
                WHERE task_id = ? AND status = 'running'
                  AND lease_token = ? AND lease_until > ?
                """,
                (encoded, timestamp, task_id, lease_token, timestamp),
            )
            return cursor.rowcount == 1

    def fail(
        self,
        task_id: str,
        lease_token: str,
        error: str,
        *,
        retryable: bool,
        now: float | None = None,
    ) -> bool:
        if not isinstance(error, str) or not error:
            raise ValueError("error必须是非空字符串")
        timestamp = time.time() if now is None else float(now)
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT attempts, max_attempts FROM ai_research_tasks
                WHERE task_id = ? AND status = 'running'
                  AND lease_token = ? AND lease_until > ?
                """,
                (task_id, lease_token, timestamp),
            ).fetchone()
            if row is None:
                return False
            status = "pending" if retryable and row["attempts"] < row["max_attempts"] else "failed"
            connection.execute(
                """
                UPDATE ai_research_tasks
                SET status = ?, error = ?, lease_token = NULL,
                    lease_until = NULL, worker_id = NULL, updated_at = ?
                WHERE task_id = ?
                """,
                (status, error[:500], timestamp, task_id),
            )
            return True

    def get(self, task_id: str) -> ResearchTask | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM ai_research_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            return self._task(row)
