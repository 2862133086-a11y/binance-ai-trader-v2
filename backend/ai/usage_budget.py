"""AI模型调用费用预算账本；所有金额使用USD微美元整数。"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import hashlib
import json
import sqlite3
import time


MAX_MONTHLY_BUDGET_USD = Decimal("16.00")


class BudgetError(RuntimeError):
    pass


def _decimal(value, name):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{name}必须是有效数字") from None
    if not number.is_finite() or number < 0:
        raise ValueError(f"{name}必须是有限非负数")
    return number


def _micros(usd):
    return int((_decimal(usd, "usd") * Decimal(1_000_000)).to_integral_value(
        rounding=ROUND_CEILING
    ))


class AIUsageBudget:
    """调用前预留、调用后按usage结算；缺少费率/预算时拒绝预留。"""

    def __init__(self, database: str, *, busy_timeout_ms: int = 5000):
        if not isinstance(database, str) or not database:
            raise ValueError("database必须是非空路径")
        if not 1 <= busy_timeout_ms <= 30000:
            raise ValueError("busy_timeout_ms超出范围")
        self.database = database
        self.busy_timeout_ms = busy_timeout_ms
        self._initialize()

    def _connect(self):
        conn = sqlite3.connect(self.database, timeout=self.busy_timeout_ms / 1000)
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")
        return conn

    @contextmanager
    def _connection(self):
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _initialize(self):
        with self._connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS ai_usage_budget (
                    request_id TEXT PRIMARY KEY,
                    month_utc TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    input_tokens_reserved INTEGER NOT NULL,
                    output_tokens_reserved INTEGER NOT NULL,
                    input_rate_per_million TEXT NOT NULL,
                    output_rate_per_million TEXT NOT NULL,
                    reserved_micros INTEGER NOT NULL,
                    actual_micros INTEGER,
                    status TEXT NOT NULL CHECK (
                        status IN ('reserved', 'settled', 'cancelled')
                    ),
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    request_fingerprint TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_ai_usage_budget_month
                ON ai_usage_budget(month_utc, status)
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS ai_usage_monthly_limits (
                    month_utc TEXT PRIMARY KEY,
                    budget_micros INTEGER NOT NULL CHECK (budget_micros > 0)
                )
            """)

    @staticmethod
    def _month(timestamp):
        return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m")

    @staticmethod
    def _cost_micros(input_tokens, output_tokens, input_rate, output_rate):
        # 每百万token报价转换为微美元时，数值上等于token数乘费率。
        total = (
            Decimal(input_tokens) * input_rate
            + Decimal(output_tokens) * output_rate
        )
        return int(total.to_integral_value(rounding=ROUND_CEILING))

    def reserve(
        self,
        *,
        request_id: str,
        provider: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        input_rate_per_million_usd,
        output_rate_per_million_usd,
        monthly_budget_usd,
        now: float | None = None,
    ) -> dict:
        for value, name in ((request_id, "request_id"), (provider, "provider"), (model, "model")):
            if not isinstance(value, str) or not value.strip() or len(value) > 128:
                raise ValueError(f"{name}无效")
        for value, name in ((input_tokens, "input_tokens"), (output_tokens, "output_tokens")):
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10_000_000:
                raise ValueError(f"{name}无效")
        input_rate = _decimal(input_rate_per_million_usd, "input_rate_per_million_usd")
        output_rate = _decimal(output_rate_per_million_usd, "output_rate_per_million_usd")
        monthly_budget = _decimal(monthly_budget_usd, "monthly_budget_usd")
        limit = _micros(monthly_budget)
        if limit <= 0:
            raise BudgetError("月度AI预算必须大于0")
        estimated = self._cost_micros(input_tokens, output_tokens, input_rate, output_rate)
        timestamp = time.time() if now is None else float(now)
        month = self._month(timestamp)
        identity = {
            "month": month, "provider": provider, "model": model,
            "input_tokens": input_tokens, "output_tokens": output_tokens,
            "input_rate": str(input_rate), "output_rate": str(output_rate),
            "budget_micros": limit,
        }
        fingerprint = hashlib.sha256(
            json.dumps(identity, sort_keys=True).encode("utf-8")
        ).hexdigest()
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT OR IGNORE INTO ai_usage_monthly_limits(month_utc, budget_micros) VALUES (?, ?)",
                (month, limit),
            )
            configured_limit = conn.execute(
                "SELECT budget_micros FROM ai_usage_monthly_limits WHERE month_utc = ?",
                (month,),
            ).fetchone()["budget_micros"]
            if configured_limit != limit:
                raise BudgetError("本月预算上限已锁定，不能通过单次请求修改")
            if monthly_budget > MAX_MONTHLY_BUDGET_USD:
                raise BudgetError("月度AI预算超过代码级硬上限16.00 USD，拒绝模型调用")
            existing = conn.execute(
                "SELECT * FROM ai_usage_budget WHERE request_id = ?", (request_id,)
            ).fetchone()
            if existing:
                if existing["request_fingerprint"] != fingerprint:
                    raise BudgetError("request_id已被不同预算参数占用")
                return self._record(existing)
            spent = conn.execute(
                """
                SELECT COALESCE(SUM(
                    CASE WHEN status='settled' THEN actual_micros
                         WHEN status='reserved' THEN reserved_micros ELSE 0 END
                ), 0) AS total
                FROM ai_usage_budget WHERE month_utc = ?
                """,
                (month,),
            ).fetchone()["total"]
            if spent + estimated > limit:
                raise BudgetError("月度AI预算不足，已拒绝模型调用预留")
            conn.execute(
                """
                INSERT INTO ai_usage_budget
                (request_id, month_utc, provider, model, input_tokens_reserved,
                 output_tokens_reserved, input_rate_per_million, output_rate_per_million,
                 reserved_micros, status, created_at, updated_at, request_fingerprint)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'reserved', ?, ?, ?)
                """,
                (request_id, month, provider, model, input_tokens, output_tokens,
                 str(input_rate), str(output_rate), estimated, timestamp, timestamp, fingerprint),
            )
            row = conn.execute(
                "SELECT * FROM ai_usage_budget WHERE request_id = ?", (request_id,)
            ).fetchone()
            return self._record(row)

    @staticmethod
    def _record(row):
        return {
            "request_id": row["request_id"],
            "month_utc": row["month_utc"],
            "provider": row["provider"],
            "model": row["model"],
            "status": row["status"],
            "reserved_micros": row["reserved_micros"],
            "actual_micros": row["actual_micros"],
        }

    def settle(
        self,
        request_id: str,
        *,
        input_tokens: int,
        output_tokens: int,
        now: float | None = None,
    ) -> dict:
        for value, name in ((input_tokens, "input_tokens"), (output_tokens, "output_tokens")):
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10_000_000:
                raise ValueError(f"{name}无效")
        timestamp = time.time() if now is None else float(now)
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM ai_usage_budget WHERE request_id = ?", (request_id,)
            ).fetchone()
            if row is None:
                raise BudgetError("找不到费用预留")
            input_rate = Decimal(row["input_rate_per_million"])
            output_rate = Decimal(row["output_rate_per_million"])
            actual = self._cost_micros(input_tokens, output_tokens, input_rate, output_rate)
            if row["status"] == "settled":
                if row["actual_micros"] != actual:
                    raise BudgetError("重复结算的usage与原记录不一致")
                return self._record(row)
            if row["status"] != "reserved":
                raise BudgetError("费用预留已取消，不能结算")
            conn.execute(
                """
                UPDATE ai_usage_budget SET status='settled', actual_micros=?, updated_at=?
                WHERE request_id=? AND status='reserved'
                """,
                (actual, timestamp, request_id),
            )
            updated = conn.execute(
                "SELECT * FROM ai_usage_budget WHERE request_id = ?", (request_id,)
            ).fetchone()
            return self._record(updated)

    def cancel(self, request_id: str, *, now: float | None = None) -> bool:
        timestamp = time.time() if now is None else float(now)
        with self._connection() as conn:
            cursor = conn.execute(
                """
                UPDATE ai_usage_budget SET status='cancelled', updated_at=?
                WHERE request_id=? AND status='reserved'
                """,
                (timestamp, request_id),
            )
            return cursor.rowcount == 1

    def monthly_usage(self, *, now: float | None = None) -> dict:
        timestamp = time.time() if now is None else float(now)
        month = self._month(timestamp)
        with self._connection() as conn:
            row = conn.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN status='settled' THEN actual_micros ELSE 0 END),0) AS actual,
                    COALESCE(SUM(CASE WHEN status='reserved' THEN reserved_micros ELSE 0 END),0) AS reserved
                FROM ai_usage_budget WHERE month_utc=?
                """,
                (month,),
            ).fetchone()
            limit_row = conn.execute(
                "SELECT budget_micros FROM ai_usage_monthly_limits WHERE month_utc = ?",
                (month,),
            ).fetchone()
            limit = limit_row["budget_micros"] if limit_row else None
            committed = row["actual"] + row["reserved"]
            return {
                "month_utc": month,
                "actual_micros": row["actual"],
                "reserved_micros": row["reserved"],
                "committed_micros": committed,
                "budget_limit_micros": limit,
                "over_budget": limit is not None and committed > limit,
            }
