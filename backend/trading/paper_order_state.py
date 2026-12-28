"""普通模拟订单状态机。

仅用于 paper trading：不连接交易所私有接口，不发送真实订单。
SQLite BEGIN IMMEDIATE + version CAS 保证多 worker 更新串行化。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import tempfile
import time
import uuid
from decimal import Decimal, InvalidOperation, localcontext
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from backend.security.sqlite_filesystem import assert_local_sqlite_filesystem


def _decimal_add_exact(left: Decimal, right: Decimal) -> Decimal:
    """Add finite Decimals without rounding under the process-wide context."""
    exponent = min(left.as_tuple().exponent, right.as_tuple().exponent)
    left_digits = len(left.as_tuple().digits) + left.as_tuple().exponent - exponent
    right_digits = len(right.as_tuple().digits) + right.as_tuple().exponent - exponent
    with localcontext() as context:
        context.prec = max(1, left_digits, right_digits) + 1
        return left + right


def _decimal_multiply_exact(left: Decimal, right: Decimal) -> Decimal:
    """Multiply finite Decimals without rounding under the process-wide context."""
    with localcontext() as context:
        context.prec = max(
            1, len(left.as_tuple().digits) + len(right.as_tuple().digits)
        )
        return left * right


class PaperTradingPausedError(RuntimeError):
    """普通模拟账户已暂停新开仓。"""


class PaperOrderStatus(str, Enum):
    NEW = "NEW"
    SUBMITTED = "SUBMITTED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCEL_PENDING = "CANCEL_PENDING"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


TERMINAL_STATUSES = {
    PaperOrderStatus.FILLED.value,
    PaperOrderStatus.CANCELLED.value,
    PaperOrderStatus.REJECTED.value,
    PaperOrderStatus.EXPIRED.value,
}

_ALLOWED_TRANSITIONS = {
    "NEW": {"SUBMITTED", "CANCELLED", "REJECTED", "EXPIRED"},
    "SUBMITTED": {"PARTIALLY_FILLED", "FILLED", "CANCEL_PENDING", "CANCELLED", "REJECTED", "EXPIRED"},
    "PARTIALLY_FILLED": {"PARTIALLY_FILLED", "FILLED", "CANCEL_PENDING", "CANCELLED", "REJECTED", "EXPIRED"},
    "CANCEL_PENDING": {"CANCEL_PENDING", "PARTIALLY_FILLED", "FILLED", "CANCELLED", "REJECTED", "EXPIRED"},
    "FILLED": set(), "CANCELLED": set(), "REJECTED": set(), "EXPIRED": set(),
}


def _number(value: Any, field: str, *, allow_zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} 必须是有限数字")
    try:
        result = float(value)
    except OverflowError as error:
        raise ValueError(f"{field} 数值超出安全范围") from error
    if not math.isfinite(result) or (result < 0 if allow_zero else result <= 0):
        raise ValueError(f"{field} 数值无效")
    return result



def _reject_json_constant(token: str):
    raise ValueError(f"JSON包含非标准数值：{token}")


def _ensure_finite_json(value: Any) -> None:
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return
    if isinstance(value, int):
        try:
            if not math.isfinite(float(value)):
                raise ValueError("JSON包含非有限数值")
        except OverflowError as error:
            raise ValueError("JSON整数超出可安全表示范围") from error
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("JSON包含非有限数值")
        return
    if isinstance(value, dict):
        for nested in value.values():
            _ensure_finite_json(nested)
    elif isinstance(value, list):
        for nested in value:
            _ensure_finite_json(nested)


def _reject_duplicate_json_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"JSON包含重复字段：{key}")
        result[key] = value
    return result


def _load_strict_json(payload: str):
    value = json.loads(
        payload,
        parse_constant=_reject_json_constant,
        object_pairs_hook=_reject_duplicate_json_keys,
    )
    _ensure_finite_json(value)
    return value



@dataclass(frozen=True)
class PaperOrder:
    order_id: str
    symbol: str
    side: str
    quantity: float
    status: str
    filled_quantity: float
    average_fill_price: float | None
    created_at: float
    updated_at: float
    version: int
    rejection_reason: str | None = None

    @property
    def remaining_quantity(self) -> float:
        return max(0.0, self.quantity - self.filled_quantity)

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES


class PaperOrderStateStore:
    """具备幂等事件、单调成交量、终态保护和乐观并发控制的纸面订单存储。"""

    def __init__(self, database_path: str | Path):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("database_path 必须是有效路径")
        self.database_path = str(database_path)
        if self.database_path != ":memory:":
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        assert_local_sqlite_filesystem(self.database_path)
        self._initialize()

    @contextmanager
    def _connect(self):
        assert_local_sqlite_filesystem(self.database_path)
        connection = sqlite3.connect(
            self.database_path, timeout=10, isolation_level=None
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        try:
            yield connection
        finally:
            connection.close()

    def _initialize(self):
        with self._connect() as db:
            if self.database_path != ":memory:":
                # WAL mode is a database-level setting, not a per-connection
                # setting. Concurrent process startup can otherwise race while
                # repeatedly changing the journal mode on every connection.
                for attempt in range(20):
                    try:
                        db.execute("PRAGMA journal_mode = WAL")
                        break
                    except sqlite3.OperationalError as error:
                        if "locked" not in str(error).lower() or attempt == 19:
                            raise
                        time.sleep(min(0.025 * (attempt + 1), 0.25))
            db.executescript("""
                CREATE TABLE IF NOT EXISTS paper_orders (
                    order_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity REAL NOT NULL CHECK(quantity > 0),
                    status TEXT NOT NULL,
                    filled_quantity REAL NOT NULL DEFAULT 0
                        CHECK(filled_quantity >= 0 AND filled_quantity <= quantity),
                    average_fill_price REAL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0,
                    rejection_reason TEXT
                );
                CREATE TABLE IF NOT EXISTS paper_order_events (
                    event_id TEXT PRIMARY KEY,
                    order_id TEXT NOT NULL REFERENCES paper_orders(order_id),
                    payload_hash TEXT NOT NULL,
                    from_status TEXT NOT NULL,
                    to_status TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS paper_fill_evidence (
                    event_id TEXT PRIMARY KEY REFERENCES paper_order_events(event_id),
                    order_id TEXT NOT NULL REFERENCES paper_orders(order_id),
                    account_key TEXT NOT NULL,
                    fill_quantity REAL NOT NULL CHECK(fill_quantity > 0),
                    fill_price REAL NOT NULL CHECK(fill_price > 0),
                    fee REAL,
                    fill_timestamp REAL NOT NULL,
                    decision_context_json TEXT NOT NULL,
                    evidence_schema_version INTEGER NOT NULL DEFAULT 1,
                    fill_time_basis TEXT NOT NULL DEFAULT 'legacy_unclassified'
                        CHECK(fill_time_basis IN (
                            'legacy_unclassified',
                            'paper_engine_event_time_seconds'
                        )),
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_paper_fill_evidence_account_time
                    ON paper_fill_evidence(account_key, fill_timestamp);
                CREATE TRIGGER IF NOT EXISTS paper_fill_evidence_no_update
                BEFORE UPDATE ON paper_fill_evidence
                BEGIN
                    SELECT RAISE(ABORT, 'paper fill evidence is immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS paper_fill_evidence_no_delete
                BEFORE DELETE ON paper_fill_evidence
                BEGIN
                    SELECT RAISE(ABORT, 'paper fill evidence is immutable');
                END;
                CREATE INDEX IF NOT EXISTS idx_paper_order_events_order
                    ON paper_order_events(order_id, created_at);
                CREATE TABLE IF NOT EXISTS paper_account_snapshots (
                    account_key TEXT PRIMARY KEY,
                    version INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS paper_funding_events (
                    event_id TEXT PRIMARY KEY,
                    account_key TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    funding_timestamp_ms INTEGER NOT NULL CHECK(funding_timestamp_ms > 0),
                    funding_rate TEXT NOT NULL,
                    mark_price TEXT NOT NULL,
                    signed_position_quantity TEXT NOT NULL,
                    cashflow TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    UNIQUE(account_key, symbol, funding_timestamp_ms)
                );
                CREATE INDEX IF NOT EXISTS idx_paper_funding_events_account_time
                    ON paper_funding_events(account_key, funding_timestamp_ms, symbol);
                CREATE TRIGGER IF NOT EXISTS paper_funding_events_no_update
                BEFORE UPDATE ON paper_funding_events
                BEGIN
                    SELECT RAISE(ABORT, 'paper funding events are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS paper_funding_events_no_delete
                BEFORE DELETE ON paper_funding_events
                BEGIN
                    SELECT RAISE(ABORT, 'paper funding events are immutable');
                END;
                CREATE TABLE IF NOT EXISTS paper_funding_cursors (
                    account_key TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    last_funding_timestamp_ms INTEGER NOT NULL CHECK(last_funding_timestamp_ms > 0),
                    status TEXT NOT NULL CHECK(status IN ('healthy', 'reconciliation_required')),
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(account_key, symbol)
                );
                CREATE TABLE IF NOT EXISTS paper_funding_ledger_accounts (
                    account_key TEXT PRIMARY KEY,
                    ledger_version INTEGER NOT NULL CHECK(ledger_version >= 0),
                    cumulative_cashflow TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('healthy', 'reconciliation_required')),
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS paper_funding_ledger_entries (
                    event_id TEXT PRIMARY KEY REFERENCES paper_funding_events(event_id),
                    account_key TEXT NOT NULL,
                    ledger_version INTEGER NOT NULL CHECK(ledger_version > 0),
                    cumulative_cashflow TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    UNIQUE(account_key, ledger_version)
                );
                CREATE INDEX IF NOT EXISTS idx_paper_funding_ledger_entries_account
                    ON paper_funding_ledger_entries(account_key, ledger_version);
                CREATE TABLE IF NOT EXISTS paper_funding_history_migrations (
                    account_key TEXT PRIMARY KEY,
                    migration_version INTEGER NOT NULL CHECK(migration_version = 1),
                    source_payload_sha256 TEXT NOT NULL,
                    migrated_payload_sha256 TEXT NOT NULL,
                    ledger_version INTEGER NOT NULL CHECK(ledger_version >= 0),
                    history_rows_migrated INTEGER NOT NULL CHECK(history_rows_migrated >= 0),
                    position_anchor_migrated INTEGER NOT NULL CHECK(position_anchor_migrated IN (0, 1)),
                    migrated_at REAL NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS paper_funding_history_migrations_no_update
                BEFORE UPDATE ON paper_funding_history_migrations
                BEGIN
                    SELECT RAISE(ABORT, 'paper funding history migrations are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS paper_funding_history_migrations_no_delete
                BEFORE DELETE ON paper_funding_history_migrations
                BEGIN
                    SELECT RAISE(ABORT, 'paper funding history migrations are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS paper_funding_ledger_entries_no_update
                BEFORE UPDATE ON paper_funding_ledger_entries
                BEGIN
                    SELECT RAISE(ABORT, 'paper funding ledger entries are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS paper_funding_ledger_entries_no_delete
                BEFORE DELETE ON paper_funding_ledger_entries
                BEGIN
                    SELECT RAISE(ABORT, 'paper funding ledger entries are immutable');
                END;
                CREATE TABLE IF NOT EXISTS paper_order_intents (
                    order_id TEXT PRIMARY KEY REFERENCES paper_orders(order_id),
                    account_key TEXT NOT NULL,
                    intent_type TEXT NOT NULL CHECK(intent_type IN ('OPEN', 'CLOSE')),
                    schema_version INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_paper_order_intents_account
                    ON paper_order_intents(account_key, intent_type, created_at);
                CREATE TABLE IF NOT EXISTS paper_account_leases (
                    account_key TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    lease_until REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS paper_account_controls (
                    account_key TEXT PRIMARY KEY,
                    paused INTEGER NOT NULL CHECK(paused IN (0, 1)),
                    reason TEXT,
                    version INTEGER NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS paper_account_control_events (
                    event_id TEXT PRIMARY KEY,
                    account_key TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    from_paused INTEGER NOT NULL CHECK(from_paused IN (0, 1)),
                    to_paused INTEGER NOT NULL CHECK(to_paused IN (0, 1)),
                    reason TEXT,
                    actor TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    UNIQUE(account_key, version)
                );
                CREATE TRIGGER IF NOT EXISTS paper_account_control_events_no_update
                BEFORE UPDATE ON paper_account_control_events
                BEGIN
                    SELECT RAISE(ABORT, 'account control audit events are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS paper_account_control_events_no_delete
                BEFORE DELETE ON paper_account_control_events
                BEGIN
                    SELECT RAISE(ABORT, 'account control audit events are immutable');
                END;
            """)
            # Existing databases predate explicit fill-time provenance. Preserve
            # their records as unclassified; never infer exchange timestamps.
            fill_columns = {
                row["name"] for row in db.execute(
                    "PRAGMA table_info(paper_fill_evidence)"
                ).fetchall()
            }
            if "fill_time_basis" not in fill_columns:
                db.execute(
                    """ALTER TABLE paper_fill_evidence
                       ADD COLUMN fill_time_basis TEXT NOT NULL
                       DEFAULT 'legacy_unclassified'
                       CHECK(fill_time_basis IN (
                           'legacy_unclassified',
                           'paper_engine_event_time_seconds'
                       ))"""
                )

    @staticmethod
    def _from_row(row: sqlite3.Row) -> PaperOrder:
        return PaperOrder(**dict(row))

    def register_order(self, order_id: str, symbol: str, side: str, quantity: float,
                     *, created_at: float | None = None,
                     account_key: str | None = None,
                     lease_owner_id: str | None = None) -> PaperOrder:
        if account_key is not None:
            raise ValueError("账户级订单必须使用register_order_with_intent")
        if not isinstance(order_id, str) or not order_id.strip():
            raise ValueError("order_id 不能为空")
        if not isinstance(symbol, str) or not symbol or symbol != symbol.upper():
            raise ValueError("symbol 必须是大写交易对")
        if side not in {"BUY", "SELL"}:
            raise ValueError("side 必须是 BUY 或 SELL")
        qty = _number(quantity, "quantity")
        timestamp = time.time() if created_at is None else _number(created_at, "created_at", allow_zero=True)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._assert_account_lease(db, account_key, lease_owner_id, timestamp)
                self._assert_no_active_order_for_account(db, account_key)
                db.execute(
                    """INSERT INTO paper_orders
                    (order_id, symbol, side, quantity, status, filled_quantity,
                     created_at, updated_at, version)
                    VALUES (?, ?, ?, ?, 'NEW', 0, ?, ?, 0)""",
                    (order_id, symbol, side, qty, timestamp, timestamp),
                )
                row = db.execute("SELECT * FROM paper_orders WHERE order_id = ?", (order_id,)).fetchone()
                db.commit()
                return self._from_row(row)
            except sqlite3.IntegrityError as error:
                db.rollback()
                raise ValueError(f"订单已存在或数据无效：{order_id}") from error
            except Exception:
                db.rollback()
                raise

    @staticmethod
    def _validate_order_intent(account_key: str, intent: dict[str, Any]) -> tuple[str, str]:
        key = PaperOrderStateStore._account_key(account_key)
        if not isinstance(intent, dict):
            raise ValueError("订单intent必须是对象")
        kind = intent.get("intent_type")
        if kind not in {"OPEN", "CLOSE"}:
            raise ValueError("intent_type必须是OPEN或CLOSE")
        pyramid_add = intent.get("pyramid_add", False)
        if not isinstance(pyramid_add, bool) or (pyramid_add and kind != "OPEN"):
            raise ValueError("pyramid_add只能是OPEN intent的布尔标记")
        if pyramid_add:
            for field in ("position_identity", "pyramid_intent_id"):
                value = intent.get(field)
                if not isinstance(value, str) or not value.strip() or len(value) > 128:
                    raise ValueError(f"pyramid add intent必须绑定{field}")
        symbol = intent.get("symbol")
        if not isinstance(symbol, str) or not symbol or symbol != symbol.upper():
            raise ValueError("intent symbol必须是大写交易对")
        asset_class = intent.get("asset_class", "crypto")
        if asset_class not in {"crypto", "us_equity_perp"}:
            raise ValueError("intent asset_class无效")
        if asset_class == "us_equity_perp":
            # Stock-perpetual orders are enabled only after the exact contract
            # has been verified from a sanitized live Binance exchangeInfo capture.
            if intent.get("contract_type") not in {"TRADIFI_PERPETUAL", "PERPETUAL"}:
                raise ValueError("美股永续必须是Binance正式上线的永续合约")
            if intent.get("underlying_type") not in {"EQUITY", "STOCK"}:
                raise ValueError("标的必须由Binance元数据明确标记为个股")
            subtypes = intent.get("underlying_subtype")
            if not isinstance(subtypes, list) or not subtypes or any(
                not isinstance(item, str) or not item or item != item.upper()
                for item in subtypes
            ):
                raise ValueError("美股永续缺少经过验证的underlying_subtype")
            excluded = {"ETF", "ETN", "INDEX", "COMMODITY", "FOREX", "FX", "FUND"}
            if excluded.intersection(subtypes):
                raise ValueError("ETF、指数、外汇、大宗商品或基金合约不在允许范围")
            if intent.get("classification_evidence") != "binance_live_exchange_info_verified":
                raise ValueError("股票合约分类尚未通过Binance实时exchangeInfo验证")
            if intent.get("contract_status") != "TRADING":
                raise ValueError("股票永续合约当前不可交易")
            if intent.get("margin_asset") != "USDT" or intent.get("settlement_asset") != "USDT":
                raise ValueError("当前仅允许USDT保证金及USDT结算的美股永续")
            if not symbol.endswith("USDT"):
                raise ValueError("美股永续交易对必须以USDT结算")
            for field in ("leverage", "project_max_leverage", "exchange_max_leverage"):
                _number(intent.get(field), field)
            if intent["leverage"] > min(
                intent["project_max_leverage"], intent["exchange_max_leverage"]
            ):
                raise ValueError("请求杠杆超过人工策略上限或Binance合约档位")
            if intent["project_max_leverage"] > 3:
                approval = intent.get("operator_leverage_approval")
                if (
                    not isinstance(approval, dict)
                    or approval.get("source") != "named_admin_operator"
                    or not isinstance(approval.get("operator_id"), str)
                    or not approval["operator_id"].strip()
                    or not isinstance(approval.get("approval_id"), str)
                    or not approval["approval_id"].strip()
                    or isinstance(approval.get("approved_at_ms"), bool)
                    or not isinstance(approval.get("approved_at_ms"), int)
                    or approval["approved_at_ms"] <= 0
                    or approval.get("approved_max_leverage") != intent["project_max_leverage"]
                ):
                    raise ValueError("超过3倍杠杆必须绑定具名管理员审批记录")
            for name, gate in (("market_gate", intent.get("market_gate")),
                               ("risk_gate", intent.get("risk_gate"))):
                if (
                    not isinstance(gate, dict)
                    or gate.get("status") != "success"
                    or gate.get("allowed") is not True
                    or gate.get("paper_only") is not True
                    or gate.get("automatic_trading_allowed") is not False
                ):
                    raise ValueError(f"美股永续缺少有效的{name}通过证据")
            for field in ("market_snapshot_sha256", "risk_snapshot_sha256"):
                value = intent.get(field)
                if not isinstance(value, str) or len(value) != 64 or any(
                    char not in "0123456789abcdef" for char in value
                ):
                    raise ValueError(f"美股永续缺少有效的{field}")
        side = intent.get("side")
        if side not in ({"long", "short"} if kind == "OPEN" else {"long", "short"}):
            raise ValueError("intent side无效")
        quantity = _number(intent.get("quantity"), "intent quantity")
        if kind == "OPEN":
            stop = intent.get("stop_loss")
            if stop is None:
                raise ValueError("OPEN intent必须持久化stop_loss")
            _number(stop, "stop_loss")
            target = intent.get("take_profit")
            if target is not None:
                _number(target, "take_profit")
            if not isinstance(intent.get("is_altcoin"), bool):
                raise ValueError("is_altcoin必须是布尔值")
            if not isinstance(intent.get("short_approved"), bool):
                raise ValueError("short_approved必须是布尔值")
            if side == "short" and intent["short_approved"] is not True:
                raise ValueError("做空intent必须显式通过专项审核")
        else:
            reason = intent.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError("CLOSE intent必须包含reason")
            identity = intent.get("position_identity")
            if not isinstance(identity, str) or not identity.strip():
                raise ValueError("CLOSE intent必须绑定position_identity")
        return key, kind

    @staticmethod
    def _validate_open_v2_intent(intent: dict[str, Any]) -> None:
        """Enforce the complete decision-time evidence contract at persistence boundaries."""
        def decimal_field(name: str, *, positive: bool) -> Decimal:
            value = intent.get(name)
            if isinstance(value, bool) or value is None:
                raise ValueError(f"OPEN v2字段{name}无效")
            try:
                number = Decimal(str(value))
            except (InvalidOperation, TypeError, ValueError):
                raise ValueError(f"OPEN v2字段{name}无效") from None
            if not number.is_finite() or (number <= 0 if positive else number < 0):
                raise ValueError(f"OPEN v2字段{name}数值范围无效")
            return number

        for field in ("market_regime", "market_regime_version"):
            value = intent.get(field)
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > 80:
                raise ValueError(f"OPEN v2字段{field}缺失或无效")
        if len(
            f"{intent['market_regime'].strip()}@"
            f"{intent['market_regime_version'].strip()}"
        ) > 80:
            raise ValueError("OPEN v2市场环境分组键过长")

        if (
            intent.get("decision_timestamp_unit") != "s"
            or intent.get("orderbook_snapshot_timestamp_unit") != "ms"
            or isinstance(intent.get("decision_context_version"), bool)
            or not isinstance(intent.get("decision_context_version"), int)
            or intent.get("decision_context_version") != 1
        ):
            raise ValueError("OPEN v2决策上下文版本或时间单位无效")

        decision_ms_decimal = decimal_field(
            "decision_timestamp", positive=True
        ) * Decimal(1000)
        if decision_ms_decimal != decision_ms_decimal.to_integral_value():
            raise ValueError("OPEN v2决策时间戳必须精确到毫秒")
        decision_ms = int(decision_ms_decimal)

        arrival_mid = decimal_field("arrival_mid_price", positive=True)
        reference_price = decimal_field(
            "notional_reference_price", positive=True
        )
        target_notional = decimal_field("target_notional_quote", positive=True)
        quantity = decimal_field("quantity", positive=True)
        if reference_price != arrival_mid or target_notional != quantity * arrival_mid:
            raise ValueError("OPEN v2名义价值必须严格使用quantity乘arrival_mid计算")
        if intent.get("notional_quote_asset") != "USDT":
            raise ValueError("OPEN v2报价资产必须是USDT")
        if intent.get("notional_reference_price_kind") != "arrival_mid":
            raise ValueError("OPEN v2名义价值参考价格必须是arrival_mid")
        if (
            isinstance(intent.get("notional_calculation_version"), bool)
            or not isinstance(intent.get("notional_calculation_version"), int)
            or intent.get("notional_calculation_version") != 1
        ):
            raise ValueError("OPEN v2名义价值计算版本无效")

        reference_timestamp = intent.get("notional_reference_timestamp_ms")
        book_timestamp = intent.get("orderbook_snapshot_timestamp")
        book_age = intent.get("orderbook_snapshot_age_ms")
        for field, value in (
            ("notional_reference_timestamp_ms", reference_timestamp),
            ("orderbook_snapshot_timestamp", book_timestamp),
            ("orderbook_snapshot_age_ms", book_age),
        ):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"OPEN v2字段{field}必须是整数")
        if (
            decision_ms > 4_102_444_800_000
            or reference_timestamp != decision_ms
            or book_timestamp <= 0
            or book_timestamp > 4_102_444_800_000
            or abs(decision_ms - book_timestamp) > 2
            or book_age < 0
            or book_age > 60_000
            or abs(max(0, decision_ms - book_timestamp) - book_age) > 2
        ):
            raise ValueError("OPEN v2订单簿时间、新鲜度或参考时间戳不一致")

        decimal_field("spread_bps", positive=False)
        decimal_field("bid_depth_usdt", positive=False)
        decimal_field("ask_depth_usdt", positive=False)

    def register_order_with_intent(
        self, order_id: str, symbol: str, side: str, quantity: float,
        *, account_key: str, intent: dict[str, Any], created_at: float | None = None,
        lease_owner_id: str | None = None,
    ) -> PaperOrder:
        """在同一事务内创建NEW订单及不可变交易intent，避免无参数订单孤儿化。"""
        key, kind = self._validate_order_intent(account_key, intent)
        schema_version = intent.get("intent_schema_version", 1)
        if (
            isinstance(schema_version, bool)
            or not isinstance(schema_version, int)
            or schema_version not in {1, 2}
        ):
            raise ValueError("订单intent schema版本无效")
        if schema_version == 2 and kind != "OPEN":
            raise ValueError("当前仅允许OPEN intent使用schema v2")
        if schema_version == 2:
            self._validate_open_v2_intent(intent)
        qty = _number(quantity, "quantity")
        if not isinstance(order_id, str) or not order_id.strip():
            raise ValueError("order_id不能为空")
        if not isinstance(symbol, str) or not symbol or symbol != symbol.upper():
            raise ValueError("symbol必须是大写交易对")
        if side not in {"BUY", "SELL"}:
            raise ValueError("side必须是BUY或SELL")
        if intent.get("symbol") != symbol or not math.isclose(float(intent["quantity"]), qty, rel_tol=1e-9, abs_tol=1e-12):
            raise ValueError("intent与订单symbol/quantity不一致")
        expected_order_side = ("BUY" if intent["side"] == "long" else "SELL") if kind == "OPEN" else ("SELL" if intent["side"] == "long" else "BUY")
        if side != expected_order_side:
            raise ValueError("intent方向与订单方向不一致")
        payload = json.dumps(intent, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        timestamp = time.time() if created_at is None else _number(created_at, "created_at", allow_zero=True)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._assert_account_lease(db, key, lease_owner_id, timestamp)
                self._assert_no_active_order_for_account(db, key)
                db.execute(
                    """INSERT INTO paper_orders
                    (order_id, symbol, side, quantity, status, filled_quantity,
                     created_at, updated_at, version)
                    VALUES (?, ?, ?, ?, 'NEW', 0, ?, ?, 0)""",
                    (order_id, symbol, side, qty, timestamp, timestamp),
                )
                db.execute(
                    """INSERT INTO paper_order_intents
                    (order_id, account_key, intent_type, schema_version, payload_json,
                     payload_hash, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (order_id, key, kind, schema_version, payload, digest, timestamp, timestamp),
                )
                row = db.execute("SELECT * FROM paper_orders WHERE order_id=?", (order_id,)).fetchone()
                db.commit()
                return self._from_row(row)
            except sqlite3.IntegrityError as error:
                db.rollback()
                raise ValueError(f"订单或intent已存在/数据无效：{order_id}") from error
            except Exception:
                db.rollback()
                raise



    def register_open_order_with_intent(
        self, order_id: str, symbol: str, side: str, quantity: float,
        *, account_key: str, intent: dict[str, Any],
        expected_account_version: int, created_at: float | None = None,
        lease_owner_id: str | None = None,
    ) -> PaperOrder:
        """原子注册OPEN intent与SUBMITTED事件，并校验账户版本仍为空仓。"""
        key, kind = self._validate_order_intent(account_key, intent)
        if kind != "OPEN":
            raise ValueError("原子开仓注册只接受OPEN intent")
        schema_version = intent.get("intent_schema_version", 1)
        if (
            isinstance(schema_version, bool)
            or not isinstance(schema_version, int)
            or schema_version not in {1, 2}
        ):
            raise ValueError("订单intent schema版本无效")
        if schema_version == 2:
            self._validate_open_v2_intent(intent)
        qty = _number(quantity, "quantity")
        if not isinstance(order_id, str) or not order_id.strip():
            raise ValueError("order_id不能为空")
        if not isinstance(symbol, str) or not symbol or symbol != symbol.upper():
            raise ValueError("symbol必须是大写交易对")
        if side not in {"BUY", "SELL"}:
            raise ValueError("side必须是BUY或SELL")
        if intent.get("symbol") != symbol or not math.isclose(
            float(intent["quantity"]), qty, rel_tol=1e-9, abs_tol=1e-12
        ):
            raise ValueError("intent与订单symbol/quantity不一致")
        expected_side = "BUY" if intent["side"] == "long" else "SELL"
        if side != expected_side:
            raise ValueError("开仓intent方向与订单方向不一致")
        if isinstance(expected_account_version, bool) or not isinstance(
            expected_account_version, int
        ) or expected_account_version < 0:
            raise ValueError("账户版本号无效")
        intent_payload = json.dumps(
            intent, ensure_ascii=False, allow_nan=False,
            sort_keys=True, separators=(",", ":"),
        )
        intent_digest = hashlib.sha256(intent_payload.encode("utf-8")).hexdigest()
        timestamp = time.time() if created_at is None else _number(
            created_at, "created_at", allow_zero=True
        )
        event_id = f"{order_id}:submitted"
        event_payload = {
            "order_id": order_id,
            "status": "SUBMITTED",
            "filled_quantity": 0.0,
            "average_fill_price": None,
            "rejection_reason": None,
            "expected_version": 0,
        }
        event_digest = hashlib.sha256(json.dumps(
            event_payload, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._assert_account_lease(db, key, lease_owner_id, timestamp)
                control = db.execute(
                    "SELECT paused FROM paper_account_controls WHERE account_key=?",
                    (key,),
                ).fetchone()
                if control is not None and control["paused"]:
                    raise PaperTradingPausedError("模拟账户已暂停新开仓")
                self._assert_no_active_order_for_account(db, key)
                account = db.execute(
                    "SELECT version, payload_json FROM paper_account_snapshots WHERE account_key=?",
                    (key,),
                ).fetchone()
                actual_version = account["version"] if account else 0
                if actual_version != expected_account_version:
                    raise RuntimeError("模拟账户版本冲突，拒绝注册过期开仓订单")
                if account is not None:
                    try:
                        account_state = _load_strict_json(account["payload_json"])
                    except (TypeError, ValueError) as error:
                        raise RuntimeError("模拟账户快照损坏，拒绝注册开仓订单") from error
                    if not isinstance(account_state, dict):
                        raise RuntimeError("模拟账户快照格式无效，拒绝注册开仓订单")
                    if account_state.get("position") is not None:
                        raise RuntimeError("模拟账户已有持仓，拒绝注册新的开仓订单")
                db.execute(
                    """INSERT INTO paper_orders
                       (order_id, symbol, side, quantity, status, filled_quantity,
                        average_fill_price, rejection_reason, created_at, updated_at, version)
                       VALUES (?, ?, ?, ?, 'SUBMITTED', 0, NULL, NULL, ?, ?, 1)""",
                    (order_id.strip(), symbol, side, qty, timestamp, timestamp),
                )
                db.execute(
                    """INSERT INTO paper_order_intents
                       (order_id, account_key, intent_type, schema_version,
                        payload_json, payload_hash, created_at, updated_at)
                       VALUES (?, ?, 'OPEN', ?, ?, ?, ?, ?)""",
                    (
                        order_id.strip(), key, schema_version, intent_payload, intent_digest,
                        timestamp, timestamp,
                    ),
                )
                db.execute(
                    """INSERT INTO paper_order_events
                       (event_id, order_id, payload_hash, from_status, to_status, created_at)
                       VALUES (?, ?, ?, 'NEW', 'SUBMITTED', ?)""",
                    (event_id, order_id.strip(), event_digest, timestamp),
                )
                row = db.execute(
                    "SELECT * FROM paper_orders WHERE order_id=?", (order_id.strip(),)
                ).fetchone()
                db.commit()
                return self._from_row(row)
            except sqlite3.IntegrityError as error:
                db.rollback()
                raise ValueError(f"开仓订单已存在或数据无效：{order_id}") from error
            except Exception:
                db.rollback()
                raise

    def register_close_order_with_snapshot(
        self, order_id: str, symbol: str, side: str, quantity: float,
        *, account_key: str, intent: dict[str, Any],
        account_state: dict[str, Any], expected_account_version: int,
        created_at: float | None = None, lease_owner_id: str | None = None,
    ) -> dict[str, Any]:
        """原子创建平仓订单/intent、SUBMITTED事件并绑定账户持仓快照。"""
        key, kind = self._validate_order_intent(account_key, intent)
        if kind != "CLOSE":
            raise ValueError("原子平仓注册只接受CLOSE intent")
        close_schema_version = intent.get("intent_schema_version", 1)
        if (
            isinstance(close_schema_version, bool)
            or not isinstance(close_schema_version, int)
            or close_schema_version != 1
        ):
            raise ValueError("CLOSE intent schema v2尚未实现上下文采集")
        qty = _number(quantity, "quantity")
        if not isinstance(order_id, str) or not order_id.strip():
            raise ValueError("order_id不能为空")
        if not isinstance(symbol, str) or not symbol or symbol != symbol.upper():
            raise ValueError("symbol必须是大写交易对")
        if side not in {"BUY", "SELL"}:
            raise ValueError("side必须是BUY或SELL")
        if intent.get("symbol") != symbol or not math.isclose(
            float(intent["quantity"]), qty, rel_tol=1e-9, abs_tol=1e-12
        ):
            raise ValueError("intent与订单symbol/quantity不一致")
        expected_side = "SELL" if intent["side"] == "long" else "BUY"
        if side != expected_side:
            raise ValueError("平仓intent方向与订单方向不一致")
        position = account_state.get("position") if isinstance(account_state, dict) else None
        if not isinstance(position, dict):
            raise ValueError("原子平仓注册要求账户快照包含持仓")
        if (
            position.get("position_id") != intent.get("position_identity")
            or position.get("symbol") != symbol
            or position.get("side") != intent.get("side")
            or position.get("close_order_id") != order_id
        ):
            raise ValueError("平仓订单intent与账户持仓绑定信息不一致")
        position_quantity = _number(position.get("quantity"), "position quantity")
        if qty > position_quantity + 1e-12:
            raise ValueError("平仓订单数量超过账户剩余持仓")
        if isinstance(expected_account_version, bool) or not isinstance(
            expected_account_version, int
        ) or expected_account_version < 0:
            raise ValueError("账户版本号无效")
        payload = self._account_payload(account_state)
        intent_payload = json.dumps(
            intent, ensure_ascii=False, allow_nan=False,
            sort_keys=True, separators=(",", ":"),
        )
        intent_digest = hashlib.sha256(intent_payload.encode("utf-8")).hexdigest()
        timestamp = time.time() if created_at is None else _number(
            created_at, "created_at", allow_zero=True
        )
        event_id = f"{order_id}:submitted"
        event_payload = {
            "order_id": order_id,
            "status": "SUBMITTED",
            "filled_quantity": 0.0,
            "average_fill_price": None,
            "rejection_reason": None,
            "expected_version": 0,
        }
        event_digest = hashlib.sha256(json.dumps(
            event_payload, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._assert_account_lease(db, key, lease_owner_id, timestamp)
                self._assert_no_active_order_for_account(db, key)
                account = db.execute(
                    "SELECT version FROM paper_account_snapshots WHERE account_key=?",
                    (key,),
                ).fetchone()
                actual_version = account["version"] if account else 0
                if actual_version != expected_account_version:
                    raise RuntimeError("模拟账户版本冲突，平仓订单与持仓绑定未提交")
                next_version = actual_version + 1
                if account is None:
                    db.execute(
                        """INSERT INTO paper_account_snapshots
                           (account_key, version, payload_json, updated_at)
                           VALUES (?, ?, ?, ?)""",
                        (key, next_version, payload, timestamp),
                    )
                else:
                    changed = db.execute(
                        """UPDATE paper_account_snapshots
                           SET version=?, payload_json=?, updated_at=?
                           WHERE account_key=? AND version=?""",
                        (next_version, payload, timestamp, key, actual_version),
                    ).rowcount
                    if changed != 1:
                        raise RuntimeError("账户快照CAS冲突，平仓订单与持仓绑定未提交")
                db.execute(
                    """INSERT INTO paper_orders
                       (order_id, symbol, side, quantity, status, filled_quantity,
                        average_fill_price, rejection_reason, created_at, updated_at, version)
                       VALUES (?, ?, ?, ?, 'SUBMITTED', 0, NULL, NULL, ?, ?, 1)""",
                    (order_id.strip(), symbol, side, qty, timestamp, timestamp),
                )
                db.execute(
                    """INSERT INTO paper_order_intents
                       (order_id, account_key, intent_type, schema_version,
                        payload_json, payload_hash, created_at, updated_at)
                       VALUES (?, ?, 'CLOSE', 1, ?, ?, ?, ?)""",
                    (
                        order_id.strip(), key, intent_payload, intent_digest,
                        timestamp, timestamp,
                    ),
                )
                db.execute(
                    """INSERT INTO paper_order_events
                       (event_id, order_id, payload_hash, from_status, to_status, created_at)
                       VALUES (?, ?, ?, 'NEW', 'SUBMITTED', ?)""",
                    (event_id, order_id.strip(), event_digest, timestamp),
                )
                row = db.execute(
                    "SELECT * FROM paper_orders WHERE order_id=?", (order_id.strip(),)
                ).fetchone()
                db.commit()
                return {
                    "account_version": next_version,
                    "account_state": account_state,
                    "order": self._from_row(row),
                    "idempotent_replay": False,
                }
            except sqlite3.IntegrityError as error:
                db.rollback()
                raise ValueError(f"平仓订单已存在或数据无效：{order_id}") from error
            except Exception:
                db.rollback()
                raise


    @staticmethod
    def verify_backup(backup_path: str | Path) -> dict[str, Any]:
        """只读验证纸面账户SQLite备份的完整性、外键、快照JSON和intent哈希。"""
        path = Path(backup_path)
        if not path.is_file():
            raise FileNotFoundError(f"备份文件不存在：{path}")
        connection = None
        try:
            connection = sqlite3.connect(
                f"file:{path.resolve()}?mode=ro", uri=True, timeout=10
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise ValueError(f"SQLite integrity_check失败：{integrity}")
            foreign_key_errors = connection.execute("PRAGMA foreign_key_check").fetchall()
            if foreign_key_errors:
                raise ValueError("备份存在外键完整性错误")
            tables = {
                row["name"] for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            required = {
                "paper_orders", "paper_order_events", "paper_order_intents",
                "paper_account_snapshots", "paper_account_leases",
            }
            if not required.issubset(tables):
                raise ValueError("备份缺少必要的纸面交易数据表")
            accounts = connection.execute(
                "SELECT account_key, version, payload_json FROM paper_account_snapshots"
            ).fetchall()
            for row in accounts:
                if not isinstance(row["account_key"], str) or not row["account_key"].strip():
                    raise ValueError("账户快照account_key无效")
                version = row["version"]
                if isinstance(version, bool) or not isinstance(version, int) or version < 0:
                    raise ValueError("账户快照版本无效")
                payload = _load_strict_json(row["payload_json"])
                if not isinstance(payload, dict):
                    raise ValueError("账户快照必须是JSON对象")
                _ensure_finite_json(payload)
            intents = connection.execute(
                """SELECT order_id, account_key, intent_type, schema_version,
                          payload_json, payload_hash
                   FROM paper_order_intents"""
            ).fetchall()
            for row in intents:
                if not isinstance(row["account_key"], str) or not row["account_key"].strip():
                    raise ValueError("订单intent账户归属无效")
                if (
                    isinstance(row["schema_version"], bool)
                    or not isinstance(row["schema_version"], int)
                    or row["schema_version"] not in {1, 2}
                ):
                    raise ValueError("订单intent schema版本无效")
                payload = _load_strict_json(row["payload_json"])
                if not isinstance(payload, dict):
                    raise ValueError("订单intent必须是JSON对象")
                payload_schema_version = payload.get("intent_schema_version", 1)
                if (
                    isinstance(payload_schema_version, bool)
                    or not isinstance(payload_schema_version, int)
                    or payload_schema_version != row["schema_version"]
                ):
                    raise ValueError("订单intent schema版本与payload不一致")
                if row["schema_version"] == 2 and row["intent_type"] != "OPEN":
                    raise ValueError("当前备份不允许CLOSE intent使用schema v2")
                canonical = json.dumps(
                    payload, ensure_ascii=False, allow_nan=False,
                    sort_keys=True, separators=(",", ":"),
                )
                digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
                if digest != row["payload_hash"]:
                    raise ValueError("订单intent哈希校验失败")
                _, validated_type = PaperOrderStateStore._validate_order_intent(
                    row["account_key"], payload,
                )
                if validated_type != row["intent_type"]:
                    raise ValueError("订单intent类型与索引字段不一致")
                order = connection.execute(
                    "SELECT symbol, side, quantity FROM paper_orders WHERE order_id=?",
                    (row["order_id"],),
                ).fetchone()
                if order is None:
                    raise ValueError("订单intent引用的订单不存在")
                expected_side = (
                    ("BUY" if payload["side"] == "long" else "SELL")
                    if validated_type == "OPEN"
                    else ("SELL" if payload["side"] == "long" else "BUY")
                )
                if (
                    order["symbol"] != payload["symbol"]
                    or order["side"] != expected_side
                    or not math.isclose(
                        float(order["quantity"]), float(payload["quantity"]),
                        rel_tol=1e-9, abs_tol=1e-12,
                    )
                ):
                    raise ValueError("备份订单与持久化intent不一致")
            orders = connection.execute(
                """SELECT order_id, status, quantity, filled_quantity,
                          average_fill_price, rejection_reason,
                          created_at, updated_at, version
                   FROM paper_orders"""
            ).fetchall()
            for order in orders:
                version = order["version"]
                if isinstance(version, bool) or not isinstance(version, int) or version < 0:
                    raise ValueError("订单版本无效")
                events = connection.execute(
                    """SELECT event_id, payload_hash, from_status, to_status, created_at
                       FROM paper_order_events WHERE order_id=?
                       ORDER BY created_at, rowid""",
                    (order["order_id"],),
                ).fetchall()
                if len(events) != version:
                    raise ValueError("订单版本与成交事件链数量不一致")
                previous_status = "NEW"
                previous_time = float(order["created_at"])
                for event in events:
                    event_hash = event["payload_hash"]
                    if (
                        not isinstance(event["event_id"], str)
                        or not event["event_id"].strip()
                        or not isinstance(event_hash, str)
                        or len(event_hash) != 64
                        or any(char not in "0123456789abcdef" for char in event_hash)
                    ):
                        raise ValueError("订单事件标识或哈希格式无效")
                    if (
                        event["from_status"] != previous_status
                        or event["to_status"] not in _ALLOWED_TRANSITIONS.get(previous_status, set())
                        or not math.isfinite(float(event["created_at"]))
                        or float(event["created_at"]) < previous_time
                    ):
                        raise ValueError("订单事件状态链或时间顺序损坏")
                    previous_status = event["to_status"]
                    previous_time = float(event["created_at"])
                if (
                    previous_status != order["status"]
                    or not math.isclose(
                        previous_time, float(order["updated_at"]),
                        rel_tol=0, abs_tol=1e-9,
                    )
                ):
                    raise ValueError("订单当前状态与成交事件链不一致")
                quantity = _number(order["quantity"], "backup order quantity")
                filled = _number(
                    order["filled_quantity"], "backup filled quantity",
                    allow_zero=True,
                )
                if filled > quantity:
                    raise ValueError("备份订单累计成交量超过订单数量")
                status = order["status"]
                average_price = order["average_fill_price"]
                if status == "FILLED" and not math.isclose(
                    filled, quantity, rel_tol=1e-9, abs_tol=1e-12
                ):
                    raise ValueError("FILLED订单累计成交量必须等于订单数量")
                if status == "PARTIALLY_FILLED" and not (
                    0 < filled < quantity
                ):
                    raise ValueError("PARTIALLY_FILLED订单成交量必须介于零与订单量之间")
                if status in {"NEW", "SUBMITTED"} and filled != 0:
                    raise ValueError("未成交订单不能包含累计成交量")
                if filled > 0:
                    _number(average_price, "backup average_fill_price")
                elif average_price is not None:
                    raise ValueError("零成交量订单不能包含成交均价")
                if status == "REJECTED" and (
                    filled > 0
                    or not isinstance(order["rejection_reason"], str)
                    or not order["rejection_reason"].strip()
                ):
                    raise ValueError("REJECTED订单不能有成交且必须记录拒绝原因")

            # Link any persisted position back to its account-scoped opening
            # intent and cumulative order fills. A structurally valid SQLite
            # backup can otherwise contain a position detached from its ledger.
            for account in accounts:
                account_state = _load_strict_json(account["payload_json"])
                position = account_state.get("position")
                if position is None:
                    continue
                if not isinstance(position, dict):
                    raise ValueError("备份账户持仓必须是JSON对象")
                entry_order_id = position.get("entry_order_id")
                if entry_order_id is not None:
                    if not isinstance(entry_order_id, str) or not entry_order_id.strip():
                        raise ValueError("备份持仓开仓订单引用无效")
                    entry = connection.execute(
                        """SELECT o.symbol, o.side, o.filled_quantity,
                                  o.average_fill_price, i.intent_type, i.payload_json
                           FROM paper_orders o
                           JOIN paper_order_intents i ON i.order_id=o.order_id
                           WHERE o.order_id=? AND i.account_key=?""",
                        (entry_order_id, account["account_key"]),
                    ).fetchone()
                    if entry is None:
                        raise ValueError("备份持仓引用的开仓订单不存在或账户归属不匹配")
                    intent = _load_strict_json(entry["payload_json"])
                    expected_side = "BUY" if position.get("side") == "long" else "SELL"
                    try:
                        position_quantity = _number(position.get("quantity"), "backup position quantity")
                        realized_quantity = _number(
                            position.get("realized_quantity", 0),
                            "backup realized quantity", allow_zero=True,
                        )
                    except (TypeError, ValueError) as error:
                        raise ValueError("备份持仓数量字段无效") from error
                    if (
                        entry["intent_type"] != "OPEN"
                        or entry["symbol"] != position.get("symbol")
                        or entry["side"] != expected_side
                        or intent.get("symbol") != position.get("symbol")
                        or intent.get("side") != position.get("side")
                        or intent.get("is_altcoin") != position.get("is_altcoin")
                        or not math.isclose(
                            float(intent.get("stop_loss")),
                            float(position.get("stop_loss")),
                            rel_tol=1e-9, abs_tol=1e-12,
                        )
                        or intent.get("take_profit") != position.get("take_profit")
                        or not math.isclose(
                            float(entry["filled_quantity"]),
                            position_quantity + realized_quantity,
                            rel_tol=1e-9, abs_tol=1e-12,
                        )
                        or (
                            float(entry["filled_quantity"]) > 0
                            and not math.isclose(
                                float(entry["average_fill_price"]),
                                float(position.get("entry_price")),
                                rel_tol=1e-8, abs_tol=1e-8,
                            )
                        )
                    ):
                        raise ValueError("备份持仓与开仓订单/intent成交参数不一致")
                close_order_id = position.get("close_order_id")
                close_filled = position.get("close_order_filled_quantity", 0)
                close_filled = _number(
                    close_filled, "backup close order filled quantity", allow_zero=True,
                )
                if close_order_id is None:
                    if close_filled != 0:
                        raise ValueError("备份持仓缺少平仓订单却记录了平仓成交量")
                else:
                    if not isinstance(close_order_id, str) or not close_order_id.strip():
                        raise ValueError("备份持仓平仓订单引用无效")
                    close = connection.execute(
                        """SELECT o.symbol, o.side, o.status, o.filled_quantity,
                                  i.intent_type, i.payload_json
                           FROM paper_orders o
                           JOIN paper_order_intents i ON i.order_id=o.order_id
                           WHERE o.order_id=? AND i.account_key=?""",
                        (close_order_id, account["account_key"]),
                    ).fetchone()
                    expected_close_side = "SELL" if position.get("side") == "long" else "BUY"
                    if close is None:
                        raise ValueError("备份持仓引用的平仓订单不存在或账户归属不匹配")
                    close_intent = _load_strict_json(close["payload_json"])
                    if (
                        close["intent_type"] != "CLOSE"
                        or close["symbol"] != position.get("symbol")
                        or close["side"] != expected_close_side
                        or close["status"] not in {"SUBMITTED", "PARTIALLY_FILLED", "CANCEL_PENDING"}
                        or close_intent.get("position_identity") != position.get("position_id")
                        or not math.isclose(
                            float(close["filled_quantity"]), close_filled,
                            rel_tol=1e-9, abs_tol=1e-12,
                        )
                    ):
                        raise ValueError("备份持仓与平仓订单/intent身份或累计成交量不一致")

            control_event_count = (
                connection.execute("SELECT COUNT(*) FROM paper_account_control_events").fetchone()[0]
                if "paper_account_control_events" in tables else 0
            )
            counts = {
                "account_count": len(accounts),
                "order_count": connection.execute("SELECT COUNT(*) FROM paper_orders").fetchone()[0],
                "intent_count": len(intents),
                "event_count": connection.execute("SELECT COUNT(*) FROM paper_order_events").fetchone()[0],
                "control_event_count": control_event_count,
                "active_lease_count": connection.execute(
                    "SELECT COUNT(*) FROM paper_account_leases WHERE lease_until > ?",
                    (time.time(),),
                ).fetchone()[0],
            }
        except (sqlite3.DatabaseError, json.JSONDecodeError) as error:
            raise ValueError(f"备份文件无法读取或结构损坏：{error}") from error
        finally:
            if connection is not None:
                connection.close()
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return {
            "valid": True, "integrity_check": "ok", "foreign_key_errors": 0,
            "sha256": digest.hexdigest(), **counts,
        }

    @staticmethod
    def _copy_database_atomically(source_path: str | Path, destination_path: str | Path):
        source = Path(source_path).expanduser()
        destination = Path(destination_path).expanduser()
        if str(source_path) == ":memory:":
            raise ValueError("内存数据库不能执行持久化备份")

        # Refuse symlinked source, destination, or parent components. Resolving
        # paths alone is insufficient because a dangling destination symlink
        # reports exists() == False and can redirect a later write.
        for candidate, label in ((source, "源数据库"), (destination, "目标文件")):
            if candidate.is_symlink():
                raise ValueError(f"{label}不能是符号链接")
            for parent in candidate.parents:
                if parent.exists() and parent.is_symlink():
                    raise ValueError(f"{label}路径不能经过符号链接目录")

        if not source.is_file():
            raise FileNotFoundError(f"源数据库不存在：{source}")
        if destination.exists():
            raise FileExistsError(f"目标文件已存在，拒绝覆盖：{destination}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        source_resolved = source.resolve(strict=True)
        destination_resolved = destination.parent.resolve(strict=True) / destination.name
        if source_resolved == destination_resolved:
            raise ValueError("源数据库与目标文件不能相同")
        if destination.name in {"", ".", ".."}:
            raise ValueError("目标文件名无效")
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{destination.name}.", suffix=".tmp", dir=str(destination.parent)
        )
        os.close(fd)
        try:
            source_db = sqlite3.connect(str(source), timeout=30)
            destination_db = sqlite3.connect(temporary_name, timeout=30)
            try:
                source_db.backup(destination_db)
                destination_db.commit()
                integrity = destination_db.execute("PRAGMA integrity_check").fetchone()[0]
                if integrity != "ok":
                    raise ValueError(f"备份完整性校验失败：{integrity}")
            finally:
                destination_db.close()
                source_db.close()
            os.chmod(temporary_name, 0o600)
            with open(temporary_name, "rb") as stream:
                os.fsync(stream.fileno())
            PaperOrderStateStore.verify_backup(temporary_name)
            # Atomic no-clobber publication: unlike os.replace(), link()
            # cannot overwrite a target created by a concurrent process.
            try:
                os.link(temporary_name, destination)
            except FileExistsError:
                raise FileExistsError(f"目标文件已存在，拒绝覆盖：{destination}")
            os.unlink(temporary_name)
            try:
                directory_fd = os.open(destination.parent, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError:
                pass
        except Exception:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass
            raise
        return destination

    def backup_to(self, destination_path: str | Path) -> dict[str, Any]:
        """生成不可覆盖的原子SQLite备份，并在发布前完成完整性核验。"""
        destination = self._copy_database_atomically(self.database_path, destination_path)
        return {"path": str(destination), **self.verify_backup(destination)}

    @classmethod
    def restore_to_new_path(cls, backup_path: str | Path, destination_path: str | Path):
        """只恢复到全新路径，绝不覆盖现有/正在运行的账户数据库。"""
        report = cls.verify_backup(backup_path)
        if report["active_lease_count"]:
            raise RuntimeError("备份仍包含有效账户租约，停止原服务并等待租约过期后再恢复")
        destination = cls._copy_database_atomically(backup_path, destination_path)
        cls.verify_backup(destination)
        return cls(destination)

    def get_order_intent(self, account_key: str, order_id: str) -> dict[str, Any] | None:
        key = self._account_key(account_key)
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM paper_order_intents WHERE account_key=? AND order_id=?",
                (key, order_id),
            ).fetchone()
        if row is None:
            return None
        try:
            payload = _load_strict_json(row["payload_json"])
            digest = hashlib.sha256(row["payload_json"].encode("utf-8")).hexdigest()
            if not isinstance(payload, dict):
                raise ValueError("intent payload格式无效")
            payload_schema_version = payload.get("intent_schema_version", 1)
            if (
                digest != row["payload_hash"]
                or isinstance(row["schema_version"], bool)
                or not isinstance(row["schema_version"], int)
                or row["schema_version"] not in {1, 2}
                or isinstance(payload_schema_version, bool)
                or not isinstance(payload_schema_version, int)
                or payload_schema_version != row["schema_version"]
                or (row["schema_version"] == 2 and row["intent_type"] != "OPEN")
            ):
                raise ValueError("intent checksum或schema版本无效")
            self._validate_order_intent(key, payload)
            if payload.get("intent_type") != row["intent_type"]:
                raise ValueError("intent类型与索引字段不一致")
            return {
                "account_key": key, "order_id": order_id,
                "intent_type": row["intent_type"], "schema_version": row["schema_version"],
                "created_at": row["created_at"], "updated_at": row["updated_at"],
                "payload": payload,
            }
        except (TypeError, json.JSONDecodeError, ValueError) as error:
            raise ValueError("订单intent损坏或校验失败") from error

    def list_order_intents(self, account_key: str, *, intent_type: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        key = self._account_key(account_key)
        if intent_type is not None and intent_type not in {"OPEN", "CLOSE"}:
            raise ValueError("intent_type无效")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 5000:
            raise ValueError("limit必须是1到5000之间的整数")
        query = "SELECT order_id FROM paper_order_intents WHERE account_key=?"
        params: list[Any] = [key]
        if intent_type is not None:
            query += " AND intent_type=?"
            params.append(intent_type)
        query += " ORDER BY created_at, order_id LIMIT ?"
        params.append(limit)
        with self._connect() as db:
            rows = db.execute(query, params).fetchall()
        return [self.get_order_intent(key, row["order_id"]) for row in rows]


    def get_account_control(self, account_key: str) -> dict[str, Any]:
        key = self._account_key(account_key)
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM paper_account_controls WHERE account_key=?",
                (key,),
            ).fetchone()
            last_event = db.execute(
                """SELECT event_id FROM paper_account_control_events
                   WHERE account_key=? ORDER BY version DESC LIMIT 1""",
                (key,),
            ).fetchone()
        if row is None:
            return {
                "account_key": key, "paused": False, "reason": None,
                "version": 0, "updated_at": None,
                "last_event_id": last_event["event_id"] if last_event else None,
            }
        return {
            "account_key": key, "paused": bool(row["paused"]),
            "reason": row["reason"], "version": row["version"],
            "updated_at": row["updated_at"],
            "last_event_id": last_event["event_id"] if last_event else None,
        }

    def set_account_trading_paused(
        self, account_key: str, paused: bool, *, reason: str | None = None,
        expected_version: int, lease_owner_id: str | None = None,
        actor: str = "system", now: float | None = None,
    ) -> dict[str, Any]:
        key = self._account_key(account_key)
        if not isinstance(paused, bool):
            raise ValueError("paused必须是bool")
        if reason is not None and (not isinstance(reason, str) or len(reason) > 512):
            raise ValueError("暂停原因必须是512字符以内的文本")
        if not isinstance(actor, str) or not actor.strip() or len(actor) > 64:
            raise ValueError("控制操作actor必须是1至64字符")
        event_reason = reason if reason is not None else ("resume" if not paused else None)
        if not paused:
            reason = None
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
            raise ValueError("账户控制版本无效")
        timestamp = time.time() if now is None else _number(now, "now", allow_zero=True)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                # Emergency pause is monotonic toward safety and may be set even
                # while another worker holds the account lease. Resume remains fenced.
                if not paused:
                    self._assert_account_lease(db, key, lease_owner_id, timestamp)
                row = db.execute(
                    "SELECT version, paused FROM paper_account_controls WHERE account_key=?",
                    (key,),
                ).fetchone()
                actual = row["version"] if row else 0
                previous_paused = bool(row["paused"]) if row else False
                if actual != expected_version:
                    raise RuntimeError("账户暂停控制版本冲突")
                next_version = actual + 1
                if row is None:
                    db.execute(
                        """INSERT INTO paper_account_controls
                           (account_key, paused, reason, version, updated_at)
                           VALUES (?, ?, ?, ?, ?)""",
                        (key, int(paused), reason, next_version, timestamp),
                    )
                else:
                    changed = db.execute(
                        """UPDATE paper_account_controls
                           SET paused=?, reason=?, version=?, updated_at=?
                           WHERE account_key=? AND version=?""",
                        (int(paused), reason, next_version, timestamp, key, actual),
                    ).rowcount
                    if changed != 1:
                        raise RuntimeError("账户暂停控制CAS冲突")
                db.execute(
                    """INSERT INTO paper_account_control_events
                       (event_id, account_key, version, from_paused, to_paused,
                        reason, actor, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        uuid.uuid4().hex, key, next_version,
                        int(previous_paused), int(paused), event_reason,
                        actor.strip(), timestamp,
                    ),
                )
                db.commit()
            except Exception:
                db.rollback()
                raise
        return self.get_account_control(key)


    def list_account_control_events(
        self, account_key: str, *, limit: int = 100
    ) -> list[dict[str, Any]]:
        key = self._account_key(account_key)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("控制审计查询limit必须在1至1000之间")
        with self._connect() as db:
            rows = db.execute(
                """SELECT event_id, account_key, version, from_paused,
                          to_paused, reason, actor, created_at
                   FROM paper_account_control_events
                   WHERE account_key=? ORDER BY version DESC LIMIT ?""",
                (key, limit),
            ).fetchall()
        return [
            {
                "event_id": row["event_id"], "account_key": row["account_key"],
                "version": row["version"], "from_paused": bool(row["from_paused"]),
                "to_paused": bool(row["to_paused"]), "reason": row["reason"],
                "actor": row["actor"], "created_at": row["created_at"],
            }
            for row in rows
        ]

    def acquire_account_lease(
        self, account_key: str, owner_id: str, *,
        ttl_seconds: float = 60.0, now: float | None = None,
    ) -> bool:
        """原子获取账户租约；未过期的其他owner不可抢占。"""
        key = self._account_key(account_key)
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id.strip()) > 128:
            raise ValueError("owner_id必须是1到128个字符")
        ttl = _number(ttl_seconds, "ttl_seconds")
        if not 5 <= ttl <= 3600:
            raise ValueError("ttl_seconds必须在5到3600秒之间")
        timestamp = time.time() if now is None else _number(now, "now", allow_zero=True)
        owner = owner_id.strip()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT owner_id, lease_until, updated_at FROM paper_account_leases WHERE account_key=?",
                    (key,),
                ).fetchone()
                if row is not None and timestamp < row["updated_at"]:
                    # Wall-clock rollback must not extend or transfer an existing lease.
                    db.commit()
                    return False
                if row is not None and row["lease_until"] > timestamp and row["owner_id"] != owner:
                    db.commit()
                    return False
                until = timestamp + ttl
                db.execute(
                    """INSERT INTO paper_account_leases(account_key, owner_id, lease_until, updated_at)
                       VALUES (?, ?, ?, ?)
                       ON CONFLICT(account_key) DO UPDATE SET
                       owner_id=excluded.owner_id, lease_until=excluded.lease_until,
                       updated_at=excluded.updated_at""",
                    (key, owner, until, timestamp),
                )
                db.commit()
                return True
            except Exception:
                db.rollback()
                raise

    def renew_account_lease(
        self, account_key: str, owner_id: str, *,
        ttl_seconds: float = 60.0, now: float | None = None,
    ) -> bool:
        """仅允许当前未过期owner续租；租约丢失后旧worker不能自行复活。"""
        key = self._account_key(account_key)
        if not isinstance(owner_id, str) or not owner_id.strip():
            raise ValueError("owner_id无效")
        ttl = _number(ttl_seconds, "ttl_seconds")
        if not 5 <= ttl <= 3600:
            raise ValueError("ttl_seconds必须在5到3600秒之间")
        timestamp = time.time() if now is None else _number(now, "now", allow_zero=True)
        with self._connect() as db:
            changed = db.execute(
                """UPDATE paper_account_leases SET lease_until=?, updated_at=?
                   WHERE account_key=? AND owner_id=? AND lease_until>?
                     AND updated_at<=?""",
                (timestamp + ttl, timestamp, key, owner_id.strip(), timestamp, timestamp),
            ).rowcount
        return changed == 1

    def release_account_lease(self, account_key: str, owner_id: str) -> bool:
        """仅允许租约owner释放，不影响其他worker已接管的租约。"""
        key = self._account_key(account_key)
        if not isinstance(owner_id, str) or not owner_id.strip():
            raise ValueError("owner_id无效")
        with self._connect() as db:
            changed = db.execute(
                "DELETE FROM paper_account_leases WHERE account_key=? AND owner_id=?",
                (key, owner_id.strip()),
            ).rowcount
        return changed == 1

    def get_account_lease(self, account_key: str) -> dict[str, Any] | None:
        key = self._account_key(account_key)
        with self._connect() as db:
            row = db.execute(
                "SELECT account_key, owner_id, lease_until, updated_at FROM paper_account_leases WHERE account_key=?",
                (key,),
            ).fetchone()
        return dict(row) if row is not None else None

    def get_order(self, order_id: str) -> PaperOrder | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM paper_orders WHERE order_id = ?", (order_id,)).fetchone()
        return self._from_row(row) if row else None

    def get_order_for_account(self, account_key: str, order_id: str) -> PaperOrder | None:
        """仅返回具有有效账户归属的订单；legacy孤儿订单对账户调用方不可见。"""
        key = self._account_key(account_key)
        if not isinstance(order_id, str) or not order_id.strip():
            raise ValueError("order_id无效")
        with self._connect() as db:
            row = db.execute(
                """SELECT o.* FROM paper_orders o
                   JOIN paper_order_intents i ON i.order_id=o.order_id
                   WHERE o.order_id=? AND i.account_key=?""",
                (order_id.strip(), key),
            ).fetchone()
        return self._from_row(row) if row else None

    def list_orders(
        self, *, active_only: bool = False, limit: int = 500,
        account_key: str | None = None,
    ) -> list[PaperOrder]:
        """列出订单；按账户过滤时仍包含无法归属账户的legacy订单以便保守对账。"""
        if not isinstance(active_only, bool):
            raise ValueError("active_only 必须是布尔值")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 5000:
            raise ValueError("limit 必须是 1 到 5000 之间的整数")
        query = "SELECT o.* FROM paper_orders o"
        params = []
        if account_key is not None:
            key = self._account_key(account_key)
            query += " LEFT JOIN paper_order_intents i ON i.order_id=o.order_id"
            query += " WHERE (i.account_key=? OR i.account_key IS NULL)"
            params.append(key)
            if active_only:
                query += " AND o.status NOT IN ('FILLED', 'CANCELLED', 'REJECTED', 'EXPIRED')"
        elif active_only:
            query += " WHERE o.status NOT IN ('FILLED', 'CANCELLED', 'REJECTED', 'EXPIRED')"
        query += " ORDER BY o.created_at, o.order_id LIMIT ?"
        params.append(limit)
        with self._connect() as db:
            rows = db.execute(query, tuple(params)).fetchall()
        return [self._from_row(row) for row in rows]


    @staticmethod
    def _account_key(value: str) -> str:
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > 128:
            raise ValueError("account_key 必须是 1 到 128 个字符")
        return value.strip()

    @staticmethod
    def _assert_no_active_order_for_account(
        db: sqlite3.Connection, account_key: str | None,
        account_state: dict[str, Any] | None = None,
    ) -> None:
        """单账户只允许一个活动订单；仅允许快照明确绑定的开仓/平仓订单更新持仓。"""
        if account_key is None:
            return
        key = PaperOrderStateStore._account_key(account_key)
        rows = db.execute(
            """SELECT o.order_id, i.intent_type FROM paper_orders o
               LEFT JOIN paper_order_intents i ON i.order_id=o.order_id
               WHERE o.status NOT IN ('FILLED', 'CANCELLED', 'REJECTED', 'EXPIRED')
                 AND (i.account_key=? OR i.account_key IS NULL)
               ORDER BY o.created_at, o.order_id LIMIT 2""",
            (key,),
        ).fetchall()
        if not rows:
            return
        position = account_state.get("position") if isinstance(account_state, dict) else None
        if len(rows) == 1 and isinstance(position, dict):
            order_id = rows[0]["order_id"]
            intent_type = rows[0]["intent_type"]
            if (
                intent_type in ("OPEN", None)
                and position.get("entry_order_id") == order_id
            ) or (
                intent_type in ("CLOSE", None)
                and position.get("close_order_id") == order_id
            ):
                return
        raise RuntimeError(
            f"账户存在未终结订单{rows[0]['order_id']}，禁止注册新的模拟订单或改写快照"
        )

    @staticmethod
    def _assert_order_account(
        db: sqlite3.Connection, order_id: str, account_key: str,
    ) -> None:
        """阻止账户级API修改其他账户的intent订单；无intent legacy订单由服务层人工隔离。"""
        key = PaperOrderStateStore._account_key(account_key)
        row = db.execute(
            "SELECT account_key FROM paper_order_intents WHERE order_id=?",
            (order_id,),
        ).fetchone()
        if row is None:
            raise RuntimeError("订单缺少有效账户intent，拒绝账户级操作")
        if row["account_key"] != key:
            raise RuntimeError("订单不属于当前账户，拒绝修改")

    @staticmethod
    def _assert_account_lease(
        db: sqlite3.Connection, account_key: str | None,
        owner_id: str | None, timestamp: float,
    ) -> None:
        """在同一写事务内校验租约owner，避免预检查后租约被抢占的TOCTOU窗口。"""
        current_time = time.time()
        if account_key is None:
            active = db.execute(
                "SELECT 1 FROM paper_account_leases WHERE lease_until>? LIMIT 1",
                (current_time,),
            ).fetchone()
            if active is not None:
                raise RuntimeError("账户租约启用时，订单写入必须提供account_key和owner_id")
            if owner_id is not None:
                raise RuntimeError("未提供account_key，无法验证账户租约")
            return
        key = PaperOrderStateStore._account_key(account_key)
        row = db.execute(
            "SELECT owner_id, lease_until, updated_at FROM paper_account_leases WHERE account_key=?",
            (key,),
        ).fetchone()
        if row is None:
            if owner_id is not None:
                raise RuntimeError("账户租约不存在，拒绝写入")
            return
        if owner_id != row["owner_id"]:
            raise RuntimeError("账户租约已过期或owner不匹配，拒绝写入")
        if current_time < row["updated_at"]:
            raise RuntimeError("系统时钟回拨，账户租约时间不可信，拒绝写入")
        if row["lease_until"] <= current_time:
            raise RuntimeError("账户租约已过期或owner不匹配，拒绝写入")

    @staticmethod
    def _account_payload(state: dict[str, Any]) -> str:
        if not isinstance(state, dict):
            raise ValueError("模拟账户快照必须是对象")
        try:
            return json.dumps(
                state, ensure_ascii=False, allow_nan=False,
                sort_keys=True, separators=(",", ":"),
            )
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError("模拟账户快照不可序列化") from error

    def load_account_snapshot(self, account_key: str) -> dict[str, Any] | None:
        key = self._account_key(account_key)
        with self._connect() as db:
            row = db.execute(
                "SELECT version, payload_json, updated_at FROM paper_account_snapshots WHERE account_key=?",
                (key,),
            ).fetchone()
        if row is None:
            return None
        try:
            state = _load_strict_json(row["payload_json"])
            _ensure_finite_json(state)
        except (TypeError, ValueError) as error:
            raise ValueError("模拟账户快照损坏") from error
        if not isinstance(state, dict):
            raise ValueError("模拟账户快照格式无效")
        return {
            "account_key": key,
            "version": row["version"],
            "updated_at": row["updated_at"],
            "state": state,
        }

    def save_account_snapshot(
        self, account_key: str, state: dict[str, Any], *, expected_version: int,
        lease_owner_id: str | None = None
    ) -> int:
        key = self._account_key(account_key)
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
            raise ValueError("账户快照版本号无效")
        payload = self._account_payload(state)
        now = time.time()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._assert_account_lease(db, key, lease_owner_id, now)
                self._assert_no_active_order_for_account(db, key, _load_strict_json(payload))
                row = db.execute(
                    "SELECT version FROM paper_account_snapshots WHERE account_key=?",
                    (key,),
                ).fetchone()
                actual = row["version"] if row else 0
                if actual != expected_version:
                    raise RuntimeError("模拟账户版本冲突，拒绝覆盖")
                new_version = actual + 1
                if row is None:
                    db.execute(
                        "INSERT INTO paper_account_snapshots(account_key, version, payload_json, updated_at) VALUES (?, ?, ?, ?)",
                        (key, new_version, payload, now),
                    )
                else:
                    db.execute(
                        "UPDATE paper_account_snapshots SET version=?, payload_json=?, updated_at=? WHERE account_key=? AND version=?",
                        (new_version, payload, now, key, actual),
                    )
                db.commit()
                return new_version
            except Exception:
                db.rollback()
                raise

    def _apply_unified_pyramid_fill_in_transaction(
        self, db, *, order_id, event_id, fill_quantity, fill_price,
        event_time, unified_pyramid_ledger, unified_pyramid_fill,
    ):
        intent_row = db.execute(
            "SELECT payload_json FROM paper_order_intents WHERE order_id=?",
            (order_id,),
        ).fetchone()
        if intent_row is None:
            raise RuntimeError("paper order is missing its immutable intent")
        intent_payload = _load_strict_json(intent_row["payload_json"])
        is_pyramid_add = intent_payload.get("pyramid_add") is True
        if not is_pyramid_add:
            if unified_pyramid_ledger is not None or unified_pyramid_fill is not None:
                raise ValueError("unified pyramid ledger can only settle an explicit pyramid_add intent")
            return None
        if unified_pyramid_ledger is None or unified_pyramid_fill is None:
            raise RuntimeError("pyramid_add intent cannot settle without unified portfolio risk transaction")
        if not isinstance(unified_pyramid_fill, dict):
            raise ValueError("unified_pyramid_fill must be a mapping")
        unified_db_path = getattr(
            getattr(unified_pyramid_ledger, "ledger", None), "database_path", None
        )
        if (not isinstance(unified_db_path, (str, Path))
                or os.path.realpath(str(unified_db_path)) != os.path.realpath(self.database_path)):
            raise ValueError("paper order and unified pyramid ledgers must share one SQLite database")
        try:
            unified_quantity = float(unified_pyramid_fill.get("quantity", -1))
            unified_price = float(unified_pyramid_fill.get("price", -1))
        except (TypeError, ValueError):
            raise ValueError("unified pyramid fill quantity/price invalid")
        if (unified_pyramid_fill.get("event_id") != event_id
                or unified_pyramid_fill.get("fill_id") != event_id
                or unified_pyramid_fill.get("position_id") != intent_payload.get("position_identity")
                or unified_pyramid_fill.get("intent_id") != intent_payload.get("pyramid_intent_id")
                or not math.isclose(unified_quantity, fill_quantity, rel_tol=1e-9, abs_tol=1e-12)
                or not math.isclose(unified_price, fill_price, rel_tol=1e-9, abs_tol=1e-12)):
            raise ValueError("unified pyramid fill must match the immutable paper intent and fill event")
        fill_args = dict(unified_pyramid_fill)
        fill_args.setdefault("now_ms", int(event_time * 1000))
        result = unified_pyramid_ledger.apply_add_fill(db_connection=db, **fill_args)
        if result.get("status") != "success":
            raise RuntimeError(
                "unified portfolio pyramid fill rejected; paper order transaction rolled back: "
                + str(result.get("reason", result.get("status")))
            )
        return {"status": result["status"],
                "risk_snapshot_hash": result.get("risk_snapshot_hash")}
    def commit_funding_settlement(
        self,
        account_key: str,
        account_state: dict[str, Any],
        *,
        expected_account_version: int,
        symbol: str,
        funding_timestamp_ms: int,
        funding_rate: str | int | float,
        mark_price: str | int | float,
        signed_position_quantity: str | int | float,
        expected_cursor_timestamp_ms: int | None,
        lease_owner_id: str | None = None,
    ) -> dict[str, Any]:
        """原子提交普通永续Paper资金费、账户快照与账户/交易对游标。"""
        from decimal import Decimal, InvalidOperation

        key = self._account_key(account_key)
        if not isinstance(symbol, str) or not symbol or symbol != symbol.upper():
            raise ValueError("资金费symbol必须是大写交易对")
        if (isinstance(funding_timestamp_ms, bool)
                or not isinstance(funding_timestamp_ms, int)
                or funding_timestamp_ms <= 0):
            raise ValueError("资金费结算时间必须是正整数毫秒")
        if (expected_cursor_timestamp_ms is not None and
                (isinstance(expected_cursor_timestamp_ms, bool)
                 or not isinstance(expected_cursor_timestamp_ms, int)
                 or expected_cursor_timestamp_ms < 0)):
            raise ValueError("资金费游标版本无效")
        if (isinstance(expected_account_version, bool)
                or not isinstance(expected_account_version, int)
                or expected_account_version < 0):
            raise ValueError("账户快照版本号无效")

        def decimal_value(value, field, *, positive=False):
            if isinstance(value, bool) or value is None:
                raise ValueError(f"{field}无效")
            try:
                number = Decimal(str(value))
            except (InvalidOperation, TypeError, ValueError):
                raise ValueError(f"{field}无效") from None
            if not number.is_finite() or (number <= 0 if positive else False):
                raise ValueError(f"{field}必须是有限的{'正数' if positive else '数值'}")
            return number

        rate = decimal_value(funding_rate, "funding_rate")
        price = decimal_value(mark_price, "mark_price", positive=True)
        quantity = decimal_value(signed_position_quantity, "signed_position_quantity")
        cashflow = _decimal_multiply_exact(
            _decimal_multiply_exact(rate, price), quantity
        ).copy_negate()
        if not cashflow.is_finite():
            raise ValueError("资金费现金流计算无效")
        event_id = f"paper:{key}:binance:futures:funding:{symbol}:{funding_timestamp_ms}"
        normalized = {
            "account_key": key, "symbol": symbol,
            "funding_timestamp_ms": funding_timestamp_ms,
            "funding_rate": format(rate, "f"),
            "mark_price": format(price, "f"),
            "signed_position_quantity": format(quantity, "f"),
            "cashflow": format(cashflow, "f"),
        }
        payload_hash = hashlib.sha256(
            json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        payload = self._account_payload(account_state)
        parsed_state = _load_strict_json(payload)
        if not isinstance(parsed_state, dict) or "balance" not in parsed_state:
            raise ValueError("资金费账户快照缺少balance")

        now = time.time()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._assert_account_lease(db, key, lease_owner_id, now)
                existing = db.execute(
                    "SELECT payload_hash, cashflow FROM paper_funding_events WHERE event_id=?",
                    (event_id,),
                ).fetchone()
                if existing is not None:
                    if existing["payload_hash"] != payload_hash:
                        raise RuntimeError("资金费事件ID内容冲突，要求对账")
                    snapshot = db.execute(
                        "SELECT version, payload_json FROM paper_account_snapshots WHERE account_key=?",
                        (key,),
                    ).fetchone()
                    if snapshot is None:
                        raise RuntimeError("资金费幂等事件存在但账户快照缺失，要求对账")
                    db.commit()
                    return {
                        "status": "duplicate", "event_id": event_id,
                        "cashflow": existing["cashflow"],
                        "account_version": snapshot["version"],
                        "account_state": _load_strict_json(snapshot["payload_json"]),
                    }

                same_second_fill = db.execute(
                    """SELECT e.event_id FROM paper_fill_evidence e
                       WHERE e.account_key=?
                         AND CAST(e.fill_timestamp AS INTEGER)=?
                       LIMIT 1""",
                    (key, funding_timestamp_ms // 1000),
                ).fetchone()
                if same_second_fill is not None:
                    self._mark_funding_reconciliation_required_in_transaction(
                        db, key, symbol=symbol,
                        cursor_timestamp_ms=funding_timestamp_ms,
                    )
                    db.commit()
                    return {
                        "status": "reconciliation_required",
                        "event_id": event_id,
                        "reason": "funding_timestamp_shares_unresolvable_unix_second_with_paper_fill",
                    }

                later_fill = db.execute(
                    """SELECT event_id FROM paper_fill_evidence
                       WHERE account_key=?
                         AND CAST(fill_timestamp AS INTEGER)>?
                       LIMIT 1""",
                    (key, funding_timestamp_ms // 1000),
                ).fetchone()
                if later_fill is not None:
                    self._mark_funding_reconciliation_required_in_transaction(
                        db, key, symbol=symbol,
                        cursor_timestamp_ms=funding_timestamp_ms,
                    )
                    db.commit()
                    return {
                        "status": "reconciliation_required",
                        "event_id": event_id,
                        "reason": "funding_event_arrived_after_later_paper_fill",
                    }

                cursor = db.execute(
                    "SELECT last_funding_timestamp_ms, status FROM paper_funding_cursors "
                    "WHERE account_key=? AND symbol=?",
                    (key, symbol),
                ).fetchone()
                actual_cursor = cursor["last_funding_timestamp_ms"] if cursor else None
                if cursor is not None and cursor["status"] != "healthy":
                    raise RuntimeError("资金费账户游标要求对账，停止结算")
                if actual_cursor != expected_cursor_timestamp_ms:
                    raise RuntimeError("资金费游标版本冲突，拒绝跳过或覆盖事件")
                if actual_cursor is not None and funding_timestamp_ms <= actual_cursor:
                    raise RuntimeError("资金费结算时间倒退或重复，要求对账")

                ledger = db.execute(
                    "SELECT ledger_version, cumulative_cashflow, status "
                    "FROM paper_funding_ledger_accounts WHERE account_key=?",
                    (key,),
                ).fetchone()
                if ledger is None:
                    prior_event_count = db.execute(
                        "SELECT COUNT(*) FROM paper_funding_events WHERE account_key=?",
                        (key,),
                    ).fetchone()[0]
                    if prior_event_count:
                        raise RuntimeError(
                            "账户存在未纳入版本账本的历史资金费事件，必须先完成迁移对账"
                        )
                    db.execute(
                        "INSERT INTO paper_funding_ledger_accounts "
                        "(account_key, ledger_version, cumulative_cashflow, status, updated_at) "
                        "VALUES (?, 0, '0', 'healthy', ?)",
                        (key, now),
                    )
                    ledger_version = 0
                    cumulative_cashflow = Decimal("0")
                else:
                    if ledger["status"] != "healthy":
                        raise RuntimeError("账户级资金费账本要求对账，停止结算")
                    ledger_version = ledger["ledger_version"]
                    cumulative_cashflow = decimal_value(
                        ledger["cumulative_cashflow"], "累计资金费账本"
                    )
                    if (
                        isinstance(ledger_version, bool)
                        or not isinstance(ledger_version, int)
                        or ledger_version < 0
                    ):
                        raise RuntimeError("账户级资金费账本版本损坏，要求对账")
                next_ledger_version = ledger_version + 1
                next_cumulative_cashflow = _decimal_add_exact(
                    cumulative_cashflow, cashflow
                )
                if not next_cumulative_cashflow.is_finite():
                    raise RuntimeError("账户级累计资金费溢出，要求对账")

                snapshot = db.execute(
                    "SELECT version, payload_json FROM paper_account_snapshots WHERE account_key=?",
                    (key,),
                ).fetchone()
                actual_version = snapshot["version"] if snapshot else 0
                if actual_version != expected_account_version:
                    raise RuntimeError("模拟账户版本冲突，拒绝覆盖资金费")
                old_state = _load_strict_json(snapshot["payload_json"]) if snapshot else None
                if not isinstance(old_state, dict) or "balance" not in old_state:
                    raise RuntimeError("资金费入账前账户快照缺失或损坏，要求对账")

                # The risk snapshot is part of the same account payload and must
                # reflect this exact cashflow before the account/event/cursor
                # transaction can commit.
                old_risk = old_state.get("account_risk")
                new_risk = parsed_state.get("account_risk")
                required_risk_fields = {
                    "current_day", "day_start_balance", "daily_net_pnl", "consecutive_losses",
                    "last_approved_trade_risk", "daily_halted", "halt_reason",
                    "equity_tracking_enabled", "last_equity",
                    "last_equity_timestamp_ms", "daily_attribution_complete",
                }
                if (
                    not isinstance(old_risk, dict)
                    or not isinstance(new_risk, dict)
                    or not required_risk_fields.issubset(old_risk)
                    or not required_risk_fields.issubset(new_risk)
                ):
                    raise RuntimeError("资金费账户风险快照缺失或字段不完整，要求对账")
                if (
                    old_risk.get("equity_tracking_enabled") is not True
                    or new_risk.get("equity_tracking_enabled") is not True
                    or old_risk.get("current_day") != new_risk.get("current_day")
                    or not isinstance(new_risk.get("current_day"), str)
                ):
                    raise RuntimeError("资金费风险权益基准或风险日不一致，要求对账")
                from datetime import datetime, timezone
                try:
                    funding_day = datetime.fromtimestamp(
                        funding_timestamp_ms / 1000, tz=timezone.utc
                    ).date().isoformat()
                except (OverflowError, OSError, ValueError):
                    raise ValueError("资金费结算时间超出风险日期范围") from None
                if new_risk["current_day"] != funding_day:
                    raise RuntimeError("资金费风险日与结算时间不一致，要求对账")

                def risk_number(state, field):
                    value = state.get(field)
                    if isinstance(value, bool) or not isinstance(value, (int, float)):
                        raise RuntimeError(f"资金费风险快照{field}无效，要求对账")
                    number = float(value)
                    if not math.isfinite(number):
                        raise RuntimeError(f"资金费风险快照{field}无效，要求对账")
                    return number

                old_equity = risk_number(old_risk, "last_equity")
                new_equity = risk_number(new_risk, "last_equity")
                old_daily_pnl = risk_number(old_risk, "daily_net_pnl")
                new_daily_pnl = risk_number(new_risk, "daily_net_pnl")
                cashflow_float = float(cashflow)
                if not math.isfinite(cashflow_float):
                    raise ValueError("资金费现金流超出风险权益数值范围")
                old_risk_timestamp = old_risk.get("last_equity_timestamp_ms")
                new_risk_timestamp = new_risk.get("last_equity_timestamp_ms")
                if (
                    isinstance(old_risk_timestamp, bool)
                    or not isinstance(old_risk_timestamp, int)
                    or old_risk_timestamp <= 0
                    or isinstance(new_risk_timestamp, bool)
                    or not isinstance(new_risk_timestamp, int)
                    or new_risk_timestamp != funding_timestamp_ms
                    or old_risk_timestamp > funding_timestamp_ms
                ):
                    raise RuntimeError("资金费风险权益时间戳不连续，要求对账")
                if not math.isclose(
                    new_equity, old_equity + cashflow_float,
                    rel_tol=1e-9, abs_tol=1e-8,
                ) or not math.isclose(
                    new_daily_pnl, old_daily_pnl + cashflow_float,
                    rel_tol=1e-9, abs_tol=1e-8,
                ):
                    raise ValueError("风险权益或日内盈亏与资金费现金流不一致")
                if (
                    not isinstance(old_risk.get("daily_halted"), bool)
                    or not isinstance(new_risk.get("daily_halted"), bool)
                    or not isinstance(old_risk.get("daily_attribution_complete"), bool)
                    or not isinstance(new_risk.get("daily_attribution_complete"), bool)
                    or isinstance(old_risk.get("consecutive_losses"), bool)
                    or not isinstance(old_risk.get("consecutive_losses"), int)
                    or old_risk.get("consecutive_losses") < 0
                    or new_risk.get("consecutive_losses") != old_risk.get("consecutive_losses")
                ):
                    raise RuntimeError("资金费风险状态字段无效或交易亏损计数被改变")
                if new_risk.get("daily_halted") is True and not new_risk.get("halt_reason"):
                    raise RuntimeError("资金费风险熔断原因缺失")
                if old_risk.get("daily_attribution_complete") is False and new_risk.get("daily_attribution_complete") is not False:
                    raise RuntimeError("资金费入账不能修复未经对账的日内归属状态")
                for field in (
                    "day_start_balance", "consecutive_losses",
                    "last_approved_trade_risk", "daily_attribution_complete",
                ):
                    if old_risk.get(field) != new_risk.get(field):
                        raise ValueError(f"资金费不应改变风险字段{field}")
                if old_risk.get("daily_halted") is True and new_risk.get("daily_halted") is not True:
                    raise ValueError("资金费入账不能清除已有风险熔断")
                old_balance = decimal_value(old_state["balance"], "previous_balance")
                new_balance = decimal_value(parsed_state["balance"], "new_balance")
                expected_balance = old_balance + cashflow
                if abs(new_balance - expected_balance) > Decimal("0.00000001"):
                    raise ValueError("新账户余额与资金费现金流不一致")
                new_version = actual_version + 1
                db.execute(
                    "INSERT INTO paper_funding_events "
                    "(event_id, account_key, symbol, funding_timestamp_ms, funding_rate, mark_price, "
                    "signed_position_quantity, cashflow, payload_hash, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (event_id, key, symbol, funding_timestamp_ms, normalized["funding_rate"],
                     normalized["mark_price"], normalized["signed_position_quantity"],
                     normalized["cashflow"], payload_hash, now),
                )
                db.execute(
                    "INSERT INTO paper_funding_ledger_entries "
                    "(event_id, account_key, ledger_version, cumulative_cashflow, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        event_id, key, next_ledger_version,
                        format(next_cumulative_cashflow, "f"), now,
                    ),
                )
                updated_ledger = db.execute(
                    "UPDATE paper_funding_ledger_accounts SET ledger_version=?, "
                    "cumulative_cashflow=?, updated_at=? "
                    "WHERE account_key=? AND ledger_version=? AND status='healthy'",
                    (
                        next_ledger_version, format(next_cumulative_cashflow, "f"),
                        now, key, ledger_version,
                    ),
                ).rowcount
                if updated_ledger != 1:
                    raise RuntimeError("账户级资金费账本CAS冲突，事务回滚")
                if snapshot is None:
                    db.execute(
                        "INSERT INTO paper_account_snapshots(account_key, version, payload_json, updated_at) "
                        "VALUES (?, ?, ?, ?)", (key, new_version, payload, now),
                    )
                else:
                    db.execute(
                        "UPDATE paper_account_snapshots SET version=?, payload_json=?, updated_at=? "
                        "WHERE account_key=? AND version=?",
                        (new_version, payload, now, key, actual_version),
                    )
                db.execute(
                    "INSERT INTO paper_funding_cursors "
                    "(account_key, symbol, last_funding_timestamp_ms, status, updated_at) "
                    "VALUES (?, ?, ?, 'healthy', ?) "
                    "ON CONFLICT(account_key, symbol) DO UPDATE SET "
                    "last_funding_timestamp_ms=excluded.last_funding_timestamp_ms, "
                    "status='healthy', updated_at=excluded.updated_at",
                    (key, symbol, funding_timestamp_ms, now),
                )
                db.commit()
                return {
                    "status": "success", "event_id": event_id,
                    "cashflow": normalized["cashflow"],
                    "account_version": new_version, "account_state": parsed_state,
                    "cursor_timestamp_ms": funding_timestamp_ms,
                    "ledger_version": next_ledger_version,
                    "cumulative_funding_cashflow": format(next_cumulative_cashflow, "f"),
                }
            except Exception:
                db.rollback()
                raise

    def _verify_funding_ledger_head_in_transaction(
        self, db, account_key: str, *, allow_reconciliation_required: bool = False
    ) -> dict[str, Any]:
        """Verify a funding ledger using the caller's active SQLite transaction."""
        from decimal import Decimal, InvalidOperation

        key = self._account_key(account_key)
        head = db.execute(
            "SELECT ledger_version, cumulative_cashflow, status "
            "FROM paper_funding_ledger_accounts WHERE account_key=?",
            (key,),
        ).fetchone()
        event_count = db.execute(
            "SELECT COUNT(*) FROM paper_funding_events WHERE account_key=?",
            (key,),
        ).fetchone()[0]
        entry_count = db.execute(
            "SELECT COUNT(*) FROM paper_funding_ledger_entries WHERE account_key=?",
            (key,),
        ).fetchone()[0]

        if head is None:
            if event_count or entry_count:
                raise RuntimeError(
                    "资金费事件或账本条目存在但账户账本head缺失，要求对账"
                )
            return {
                "account_key": key,
                "ledger_version": 0,
                "cumulative_cashflow": "0",
                "status": "healthy",
            }

        version = head["ledger_version"]
        if isinstance(version, bool) or not isinstance(version, int) or version < 0:
            raise RuntimeError("资金费账本head版本无效，要求对账")
        if (
            head["status"] != "healthy"
            and not (
                allow_reconciliation_required
                and head["status"] == "reconciliation_required"
            )
        ):
            raise RuntimeError("资金费账本已暂停，要求对账")
        if event_count != version or entry_count != version:
            raise RuntimeError("资金费账本head版本与事件/条目数量不一致，要求对账")

        def amount(value, label):
            try:
                parsed = Decimal(str(value))
            except (InvalidOperation, TypeError, ValueError):
                raise RuntimeError(f"{label}不是有效十进制金额，要求对账") from None
            if not parsed.is_finite():
                raise RuntimeError(f"{label}不是有限金额，要求对账")
            return parsed

        head_total = amount(head["cumulative_cashflow"], "资金费账本head累计金额")
        running_total = Decimal("0")
        rows = db.execute(
            """SELECT e.event_id, e.account_key, e.ledger_version,
                      e.cumulative_cashflow, f.account_key AS event_account_key,
                      f.symbol, f.funding_timestamp_ms, f.funding_rate,
                      f.mark_price, f.signed_position_quantity, f.cashflow,
                      f.payload_hash
               FROM paper_funding_ledger_entries e
               LEFT JOIN paper_funding_events f ON f.event_id=e.event_id
               WHERE e.account_key=? ORDER BY e.ledger_version""",
            (key,),
        ).fetchall()
        seen_event_ids = set()
        for expected_version, row in enumerate(rows, start=1):
            if (
                row["ledger_version"] != expected_version
                or row["event_account_key"] != key
                or row["event_id"] in seen_event_ids
            ):
                raise RuntimeError("资金费账本事件身份或版本序列不连续，要求对账")
            seen_event_ids.add(row["event_id"])
            if (
                not isinstance(row["symbol"], str)
                or not row["symbol"]
                or row["symbol"] != row["symbol"].upper()
                or isinstance(row["funding_timestamp_ms"], bool)
                or not isinstance(row["funding_timestamp_ms"], int)
                or row["funding_timestamp_ms"] <= 0
            ):
                raise RuntimeError("资金费事件交易对或时间戳无效，要求对账")
            rate = amount(row["funding_rate"], "资金费事件费率")
            price = amount(row["mark_price"], "资金费事件标记价格")
            quantity = amount(
                row["signed_position_quantity"], "资金费事件持仓数量"
            )
            cashflow = amount(row["cashflow"], "资金费事件现金流")
            if price <= 0:
                raise RuntimeError("资金费事件标记价格必须为正数，要求对账")
            expected_cashflow = _decimal_multiply_exact(
                _decimal_multiply_exact(rate, price), quantity
            ).copy_negate()
            if cashflow != expected_cashflow:
                raise RuntimeError("资金费事件现金流与费率/价格/持仓数量不一致，要求对账")
            expected_event_id = (
                f"paper:{key}:binance:futures:funding:"
                f"{row['symbol']}:{row['funding_timestamp_ms']}"
            )
            if row["event_id"] != expected_event_id:
                raise RuntimeError("资金费事件ID与账户/交易对/时间戳不一致，要求对账")
            normalized = {
                "account_key": key,
                "symbol": row["symbol"],
                "funding_timestamp_ms": row["funding_timestamp_ms"],
                "funding_rate": format(rate, "f"),
                "mark_price": format(price, "f"),
                "signed_position_quantity": format(quantity, "f"),
                "cashflow": format(cashflow, "f"),
            }
            expected_payload_hash = hashlib.sha256(
                json.dumps(
                    normalized, sort_keys=True, separators=(",", ":")
                ).encode("utf-8")
            ).hexdigest()
            if row["payload_hash"] != expected_payload_hash:
                raise RuntimeError("资金费事件payload哈希与不可变字段不一致，要求对账")
            running_total = _decimal_add_exact(running_total, cashflow)
            entry_total = amount(
                row["cumulative_cashflow"], "资金费账本前缀累计金额"
            )
            if entry_total != running_total:
                raise RuntimeError("资金费账本前缀累计金额与不可变事件不一致，要求对账")

        if running_total != head_total:
            raise RuntimeError("资金费账本head累计金额与事件前缀不一致，要求对账")
        return {
            "account_key": key,
            "ledger_version": version,
            "cumulative_cashflow": format(head_total, "f"),
            "status": head["status"],
        }

    def verify_funding_ledger_head(self, account_key: str) -> dict[str, Any]:
        """Verify the account ledger head in a dedicated read transaction."""
        key = self._account_key(account_key)
        with self._connect() as db:
            db.execute("BEGIN")
            try:
                result = self._verify_funding_ledger_head_in_transaction(db, key)
                db.commit()
                return result
            except Exception:
                db.rollback()
                raise

    def verify_funding_history_anchors(
        self, account_key: str, account_state: dict[str, Any]
    ) -> dict[str, Any]:
        """Verify persisted Paper trade anchors against immutable fills and ledger prefixes."""
        from decimal import Decimal, InvalidOperation

        key = self._account_key(account_key)
        if not isinstance(account_state, dict):
            raise ValueError("资金费历史锚点验证需要账户状态对象")
        history = account_state.get("history")
        position = account_state.get("position")
        if not isinstance(history, list) or (
            position is not None and not isinstance(position, dict)
        ):
            raise ValueError("资金费历史锚点验证收到无效持仓或历史")

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                try:
                    head = self._verify_funding_ledger_head_in_transaction(
                        db, key, allow_reconciliation_required=True
                    )
                except RuntimeError:
                    self._mark_funding_reconciliation_required_in_transaction(db, key)
                    db.commit()
                    return {
                        "account_key": key,
                        "status": "reconciliation_required",
                        "reason": "funding_ledger_integrity_failed",
                    }

                if head["status"] == "reconciliation_required":
                    db.commit()
                    return {
                        "account_key": key,
                        "status": "reconciliation_required",
                        "reason": "funding_ledger_already_paused",
                        "ledger_version": head["ledger_version"],
                        "cumulative_cashflow": head["cumulative_cashflow"],
                    }

                entries = db.execute(
                    """SELECT e.event_id, e.ledger_version, e.cumulative_cashflow,
                              f.cashflow, f.funding_timestamp_ms, f.symbol,
                              f.signed_position_quantity, f.created_at AS event_created_at
                       FROM paper_funding_ledger_entries e
                       JOIN paper_funding_events f ON f.event_id=e.event_id
                       WHERE e.account_key=? ORDER BY e.ledger_version""",
                    (key,),
                ).fetchall()

                def pause(reason):
                    self._mark_funding_reconciliation_required_in_transaction(db, key)
                    db.commit()
                    return {
                        "account_key": key,
                        "status": "reconciliation_required",
                        "reason": reason,
                        "ledger_version": head["ledger_version"],
                        "cumulative_cashflow": head["cumulative_cashflow"],
                    }

                def parse_amount(value, label):
                    try:
                        amount = Decimal(str(value))
                    except (InvalidOperation, TypeError, ValueError):
                        raise RuntimeError(f"{label}不是有效十进制金额") from None
                    if not amount.is_finite():
                        raise RuntimeError(f"{label}不是有限金额")
                    return amount

                if not history and position is None:
                    for row in entries:
                        try:
                            signed_quantity = parse_amount(
                                row["signed_position_quantity"],
                                "资金费事件持仓数量",
                            )
                        except RuntimeError:
                            return pause("funding_event_position_quantity_invalid")
                        if signed_quantity != 0:
                            return pause("nonzero_funding_event_without_trade_history")

                def derive_prefix(fill_timestamp, label):
                    if (
                        isinstance(fill_timestamp, bool)
                        or not isinstance(fill_timestamp, (int, float))
                        or not math.isfinite(float(fill_timestamp))
                        or fill_timestamp < 0
                    ):
                        return f"{label}_fill_timestamp_invalid"
                    fill_second = int(fill_timestamp)
                    if any(
                        row["funding_timestamp_ms"] // 1000 == fill_second
                        for row in entries
                    ):
                        return f"{label}_shares_unresolvable_funding_second"
                    expected = [
                        row for row in entries
                        if row["funding_timestamp_ms"] // 1000 < fill_second
                    ]
                    actual = [
                        row for row in entries
                        if row["ledger_version"] <= len(expected)
                    ]
                    if {row["event_id"] for row in expected} != {
                        row["event_id"] for row in actual
                    }:
                        return f"{label}_ledger_prefix_does_not_match_fill_time"
                    expected_total = Decimal("0")
                    for row in expected:
                        expected_total = _decimal_add_exact(
                            expected_total,
                            parse_amount(row["cashflow"], "资金费事件现金流"),
                        )
                    return len(expected), format(expected_total, "f")

                def verify_prefix(version, cashflow, fill_timestamp, label):
                    if (
                        isinstance(version, bool)
                        or not isinstance(version, int)
                        or version < 0
                        or version > head["ledger_version"]
                    ):
                        return f"{label}_anchor_fields_invalid"
                    try:
                        anchor_amount = parse_amount(cashflow, label)
                    except RuntimeError:
                        return f"{label}_anchor_amount_invalid"
                    derived = derive_prefix(fill_timestamp, label)
                    if isinstance(derived, str):
                        return derived
                    expected_version, expected_cashflow = derived
                    if version != expected_version:
                        return f"{label}_ledger_prefix_does_not_match_fill_time"
                    if anchor_amount != parse_amount(expected_cashflow, label):
                        return f"{label}_cumulative_cashflow_mismatch"
                    return None

                def fetch_fill(order_id, symbol, *, event_id=None):
                    query = """SELECT e.event_id, e.order_id, e.account_key,
                                      e.fill_quantity, e.fill_price, e.fee,
                                      e.fill_timestamp, e.fill_time_basis, o.symbol,
                                      o.side AS order_side, o.quantity AS order_quantity,
                                      o.filled_quantity,
                                      o.average_fill_price AS order_average_fill_price,
                                      o.status AS order_status, i.intent_type,
                                      i.payload_json AS intent_json, ev.to_status,
                                      ev.created_at AS event_timestamp
                               FROM paper_fill_evidence e
                               JOIN paper_orders o ON o.order_id=e.order_id
                               JOIN paper_order_intents i
                                 ON i.order_id=o.order_id AND i.account_key=e.account_key
                               JOIN paper_order_events ev
                                 ON ev.event_id=e.event_id AND ev.order_id=o.order_id
                               WHERE e.account_key=? AND e.order_id=? AND o.symbol=?"""
                    params = [key, order_id, symbol]
                    if event_id is not None:
                        query += " AND e.event_id=?"
                        params.append(event_id)
                    query += " ORDER BY e.fill_timestamp, e.event_id"
                    return db.execute(query, params).fetchall()

                def validate_fill(row, expected_intent, *, final_close=False):
                    if (
                        row["intent_type"] != expected_intent
                        or row["order_status"] != "FILLED"
                        or row["to_status"] != "FILLED"
                        or row["fill_time_basis"] != "paper_engine_event_time_seconds"
                        or not math.isclose(
                            row["fill_timestamp"], row["event_timestamp"],
                            rel_tol=0, abs_tol=1e-9,
                        )
                        or isinstance(row["fill_timestamp"], bool)
                        or not isinstance(row["fill_timestamp"], (int, float))
                        or not math.isfinite(float(row["fill_timestamp"]))
                        or row["fill_timestamp"] < 0
                        or isinstance(row["fill_quantity"], bool)
                        or not isinstance(row["fill_quantity"], (int, float))
                        or not math.isfinite(float(row["fill_quantity"]))
                        or row["fill_quantity"] <= 0
                        or row["fill_quantity"] > row["order_quantity"] + 1e-12
                        or isinstance(row["fill_price"], bool)
                        or not isinstance(row["fill_price"], (int, float))
                        or not math.isfinite(float(row["fill_price"]))
                        or row["fill_price"] <= 0
                        or isinstance(row["fee"], bool)
                        or not isinstance(row["fee"], (int, float))
                        or not math.isfinite(float(row["fee"]))
                        or row["fee"] < 0
                        or not math.isclose(
                            row["filled_quantity"], row["order_quantity"],
                            rel_tol=1e-9, abs_tol=1e-12,
                        )
                    ):
                        return None
                    if not final_close and not math.isclose(
                        row["fill_quantity"], row["order_quantity"],
                        rel_tol=1e-9, abs_tol=1e-12,
                    ):
                        return None
                    try:
                        intent = _load_strict_json(row["intent_json"])
                    except (TypeError, ValueError):
                        return None
                    if (
                        not isinstance(intent, dict)
                        or intent.get("intent_type") != expected_intent
                        or intent.get("symbol") != row["symbol"]
                    ):
                        return None
                    return intent

                def fetch_close_fills(symbol):
                    return db.execute(
                        """SELECT e.event_id, e.order_id, e.account_key,
                                  e.fill_quantity, e.fill_price, e.fee,
                                  e.fill_timestamp, e.fill_time_basis, o.symbol,
                                  o.side AS order_side, o.quantity AS order_quantity,
                                  o.filled_quantity,
                                  o.average_fill_price AS order_average_fill_price,
                                  o.status AS order_status, i.intent_type,
                                  i.payload_json AS intent_json, ev.to_status,
                                  ev.created_at AS event_timestamp
                           FROM paper_fill_evidence e
                           JOIN paper_orders o ON o.order_id=e.order_id
                           JOIN paper_order_intents i
                             ON i.order_id=o.order_id AND i.account_key=e.account_key
                           JOIN paper_order_events ev
                             ON ev.event_id=e.event_id AND ev.order_id=o.order_id
                           WHERE e.account_key=? AND o.symbol=? AND i.intent_type='CLOSE'
                           ORDER BY e.fill_timestamp, e.event_id""",
                        (key, symbol),
                    ).fetchall()

                def is_finite_number(value):
                    return (
                        not isinstance(value, bool)
                        and isinstance(value, (int, float))
                        and math.isfinite(float(value))
                    )

                def replay_closed_trade_fills(
                    trade, position_id, symbol, side, open_time,
                    open_fill, close_order_id, close_event_id,
                ):
                    if (
                        not is_finite_number(trade.get("quantity"))
                        or trade["quantity"] <= 0
                        or not is_finite_number(trade.get("entry_price"))
                        or trade["entry_price"] <= 0
                        or not is_finite_number(trade.get("entry_fee"))
                        or trade["entry_fee"] < 0
                        or not is_finite_number(trade.get("exit_price"))
                        or trade["exit_price"] <= 0
                        or not is_finite_number(trade.get("exit_fee"))
                        or trade["exit_fee"] < 0
                        or not is_finite_number(trade.get("gross_pnl"))
                    ):
                        return "history_trade_fill_totals_invalid"
                    if (
                        not math.isclose(
                            open_fill["fill_quantity"], trade["quantity"],
                            rel_tol=1e-9, abs_tol=1e-12,
                        )
                        or not math.isclose(
                            open_fill["fill_price"], trade["entry_price"],
                            rel_tol=1e-8, abs_tol=1e-8,
                        )
                        or not math.isclose(
                            open_fill["fee"], trade["entry_fee"],
                            rel_tol=1e-8, abs_tol=1e-8,
                        )
                    ):
                        return "history_open_fill_does_not_match_trade_totals"

                    candidates = fetch_close_fills(symbol)
                    groups = {}
                    for row in candidates:
                        try:
                            intent = _load_strict_json(row["intent_json"])
                        except (TypeError, ValueError):
                            return "history_close_intent_json_invalid"
                        if (
                            not isinstance(intent, dict)
                            or intent.get("intent_type") != "CLOSE"
                            or intent.get("symbol") != symbol
                            or not isinstance(intent.get("position_identity"), str)
                            or not intent["position_identity"].strip()
                        ):
                            return "history_close_intent_identity_invalid"
                        if intent["position_identity"] != position_id:
                            continue
                        if (
                            intent.get("side") != side
                            or not is_finite_number(intent.get("quantity"))
                            or not is_finite_number(row["order_quantity"])
                            or not math.isclose(
                                intent["quantity"], row["order_quantity"],
                                rel_tol=1e-9, abs_tol=1e-12,
                            )
                        ):
                            return "history_close_intent_order_mismatch"
                        if (
                            row["fill_time_basis"] != "paper_engine_event_time_seconds"
                            or row["order_side"] != (
                                "SELL" if side == "long" else "BUY"
                            )
                            or row["order_status"] not in {"FILLED", "CANCELLED"}
                            or row["to_status"] not in {
                                "PARTIALLY_FILLED", "CANCEL_PENDING", "FILLED",
                            }
                            or isinstance(row["fill_timestamp"], bool)
                            or not isinstance(row["fill_timestamp"], (int, float))
                            or not math.isfinite(float(row["fill_timestamp"]))
                            or row["fill_timestamp"] < open_time
                            or not math.isclose(
                                row["fill_timestamp"], row["event_timestamp"],
                                rel_tol=0, abs_tol=1e-9,
                            )
                            or isinstance(row["fill_quantity"], bool)
                            or not isinstance(row["fill_quantity"], (int, float))
                            or not math.isfinite(float(row["fill_quantity"]))
                            or row["fill_quantity"] <= 0
                            or row["fill_quantity"] > row["order_quantity"] + 1e-12
                            or isinstance(row["fill_price"], bool)
                            or not isinstance(row["fill_price"], (int, float))
                            or not math.isfinite(float(row["fill_price"]))
                            or row["fill_price"] <= 0
                            or isinstance(row["fee"], bool)
                            or not isinstance(row["fee"], (int, float))
                            or not math.isfinite(float(row["fee"]))
                            or row["fee"] < 0
                        ):
                            return "history_close_fill_evidence_invalid"
                        if any(
                            entry["funding_timestamp_ms"] // 1000
                            == int(row["fill_timestamp"])
                            for entry in entries
                        ):
                            return "history_close_fill_shares_unresolvable_funding_second"
                        groups.setdefault(row["order_id"], []).append(row)

                    if not groups or close_order_id not in groups:
                        return "history_close_fill_evidence_incomplete"
                    total_quantity = 0.0
                    total_notional = 0.0
                    total_fee = 0.0
                    total_gross = 0.0
                    all_close_rows = []
                    final_close_time = None
                    for order_id, rows in groups.items():
                        first = rows[0]
                        if any(
                            row["order_status"] != first["order_status"]
                            or row["order_quantity"] != first["order_quantity"]
                            or row["filled_quantity"] != first["filled_quantity"]
                            or row["order_average_fill_price"] != first["order_average_fill_price"]
                            or row["order_side"] != first["order_side"]
                            for row in rows
                        ):
                            return "history_close_order_snapshot_inconsistent"
                        order_quantity = first["order_quantity"]
                        order_filled = first["filled_quantity"]
                        order_status = first["order_status"]
                        if (
                            not is_finite_number(order_quantity)
                            or order_quantity <= 0
                            or not is_finite_number(order_filled)
                            or order_filled <= 0
                            or order_filled > order_quantity + 1e-12
                            or not is_finite_number(first["order_average_fill_price"])
                            or first["order_average_fill_price"] <= 0
                        ):
                            return "history_close_order_totals_invalid"
                        if any(
                            rows[row_index]["fill_timestamp"]
                            <= rows[row_index - 1]["fill_timestamp"]
                            for row_index in range(1, len(rows))
                        ):
                            return "history_close_order_fill_time_not_strictly_increasing"
                        all_close_rows.extend(rows)
                        group_quantity = math.fsum(row["fill_quantity"] for row in rows)
                        group_notional = math.fsum(
                            row["fill_quantity"] * row["fill_price"] for row in rows
                        )
                        group_fee = math.fsum(row["fee"] for row in rows)
                        if (
                            not math.isclose(
                                group_quantity, order_filled,
                                rel_tol=1e-9, abs_tol=1e-12,
                            )
                            or not math.isclose(
                                group_notional / group_quantity,
                                first["order_average_fill_price"],
                                rel_tol=1e-8, abs_tol=1e-8,
                            )
                        ):
                            return "history_close_order_fill_aggregate_mismatch"
                        filled_events = [
                            row for row in rows if row["to_status"] == "FILLED"
                        ]
                        if order_status == "FILLED":
                            if (
                                not math.isclose(
                                    order_filled, order_quantity,
                                    rel_tol=1e-9, abs_tol=1e-12,
                                )
                                or len(filled_events) != 1
                                or filled_events[0]["event_id"] != rows[-1]["event_id"]
                            ):
                                return "history_filled_close_order_terminal_evidence_invalid"
                        elif (
                            order_status != "CANCELLED"
                            or order_filled >= order_quantity - 1e-12
                            or filled_events
                        ):
                            return "history_cancelled_close_order_terminal_evidence_invalid"
                        if order_id == close_order_id:
                            if order_status != "FILLED" or len(filled_events) != 1:
                                return "history_final_close_order_not_fully_filled"
                            if filled_events[0]["event_id"] != close_event_id:
                                return "history_final_close_event_identity_mismatch"
                            final_close_time = filled_events[0]["fill_timestamp"]
                        total_quantity += group_quantity
                        total_notional += group_notional
                        total_fee += group_fee
                        for row in rows:
                            total_gross += (
                                (row["fill_price"] - trade["entry_price"])
                                * row["fill_quantity"]
                                if side == "long"
                                else (trade["entry_price"] - row["fill_price"])
                                * row["fill_quantity"]
                            )
                    if (
                        not math.isclose(
                            total_quantity, trade["quantity"],
                            rel_tol=1e-9, abs_tol=1e-12,
                        )
                        or not math.isclose(
                            total_notional / total_quantity, trade["exit_price"],
                            rel_tol=1e-8, abs_tol=1e-8,
                        )
                        or not math.isclose(
                            total_fee, trade["exit_fee"],
                            rel_tol=1e-8, abs_tol=1e-8,
                        )
                        or not math.isclose(
                            total_gross, trade["gross_pnl"],
                            rel_tol=1e-8, abs_tol=1e-8,
                        )
                        or final_close_time is None
                        or final_close_time != max(
                            row["fill_timestamp"] for row in all_close_rows
                        )
                        or any(
                            row["event_id"] != close_event_id
                            and row["fill_timestamp"] >= final_close_time
                            for row in all_close_rows
                        )
                    ):
                        return "history_close_trade_fill_totals_mismatch"
                    return {
                        "close_time": final_close_time,
                        "close_fills": all_close_rows,
                    }

                def replay_open_position_close_fills(
                    position_state, position_id, symbol, side, open_time, open_fill,
                ):
                    numeric_fields = (
                        "quantity", "realized_quantity", "entry_price", "entry_fee",
                        "realized_entry_fee", "realized_gross_pnl",
                        "realized_exit_fee", "close_order_filled_quantity",
                    )
                    if any(
                        not is_finite_number(position_state.get(name))
                        for name in numeric_fields
                    ):
                        return "open_position_close_replay_numeric_state_invalid"
                    if (
                        position_state["quantity"] <= 0
                        or position_state["realized_quantity"] < 0
                        or position_state["entry_price"] <= 0
                        or position_state["entry_fee"] < 0
                        or position_state["realized_entry_fee"] < 0
                        or position_state["realized_exit_fee"] < 0
                        or position_state["close_order_filled_quantity"] < 0
                    ):
                        return "open_position_close_replay_numeric_state_out_of_range"
                    initial_quantity = (
                        position_state["quantity"] + position_state["realized_quantity"]
                    )
                    initial_entry_fee = (
                        position_state["entry_fee"] + position_state["realized_entry_fee"]
                    )
                    expected_realized_entry_fee = (
                        open_fill["fee"] * position_state["realized_quantity"]
                        / initial_quantity
                    )
                    if (
                        not math.isclose(
                            open_fill["fill_quantity"], initial_quantity,
                            rel_tol=1e-9, abs_tol=1e-12,
                        )
                        or not math.isclose(
                            position_state["realized_entry_fee"],
                            expected_realized_entry_fee,
                            rel_tol=1e-8, abs_tol=1e-8,
                        )
                        or not math.isclose(
                            open_fill["fill_price"], position_state["entry_price"],
                            rel_tol=1e-8, abs_tol=1e-8,
                        )
                        or not math.isclose(
                            open_fill["fee"], initial_entry_fee,
                            rel_tol=1e-8, abs_tol=1e-8,
                        )
                    ):
                        return "open_position_open_fill_totals_mismatch"

                    candidates = fetch_close_fills(symbol)
                    groups = {}
                    all_close_rows = []
                    active_order_ids = set()
                    total_quantity = 0.0
                    total_gross = 0.0
                    total_fee = 0.0
                    for row in candidates:
                        try:
                            intent = _load_strict_json(row["intent_json"])
                        except (TypeError, ValueError):
                            return "open_position_close_intent_json_invalid"
                        if (
                            not isinstance(intent, dict)
                            or intent.get("intent_type") != "CLOSE"
                            or intent.get("symbol") != symbol
                            or not isinstance(intent.get("position_identity"), str)
                            or not intent["position_identity"].strip()
                        ):
                            return "open_position_close_intent_identity_invalid"
                        if intent["position_identity"] != position_id:
                            continue
                        if (
                            intent.get("side") != side
                            or not is_finite_number(intent.get("quantity"))
                            or not is_finite_number(row["order_quantity"])
                            or not math.isclose(
                                intent["quantity"], row["order_quantity"],
                                rel_tol=1e-9, abs_tol=1e-12,
                            )
                            or row["fill_time_basis"] != "paper_engine_event_time_seconds"
                            or row["order_side"] != (
                                "SELL" if side == "long" else "BUY"
                            )
                            or row["order_status"] not in {
                                "FILLED", "CANCELLED", "PARTIALLY_FILLED", "CANCEL_PENDING",
                            }
                            or row["to_status"] not in {
                                "PARTIALLY_FILLED", "CANCEL_PENDING", "FILLED",
                            }
                            or isinstance(row["fill_timestamp"], bool)
                            or not isinstance(row["fill_timestamp"], (int, float))
                            or not math.isfinite(float(row["fill_timestamp"]))
                            or row["fill_timestamp"] < open_time
                            or not math.isclose(
                                row["fill_timestamp"], row["event_timestamp"],
                                rel_tol=0, abs_tol=1e-9,
                            )
                            or isinstance(row["fill_quantity"], bool)
                            or not isinstance(row["fill_quantity"], (int, float))
                            or not math.isfinite(float(row["fill_quantity"]))
                            or row["fill_quantity"] <= 0
                            or row["fill_quantity"] > row["order_quantity"] + 1e-12
                            or isinstance(row["fill_price"], bool)
                            or not isinstance(row["fill_price"], (int, float))
                            or not math.isfinite(float(row["fill_price"]))
                            or row["fill_price"] <= 0
                            or isinstance(row["fee"], bool)
                            or not isinstance(row["fee"], (int, float))
                            or not math.isfinite(float(row["fee"]))
                            or row["fee"] < 0
                        ):
                            return "open_position_close_fill_evidence_invalid"
                        if any(
                            entry["funding_timestamp_ms"] // 1000
                            == int(row["fill_timestamp"])
                            for entry in entries
                        ):
                            return "open_position_close_fill_shares_unresolvable_funding_second"
                        groups.setdefault(row["order_id"], []).append(row)

                    for order_id, rows in groups.items():
                        all_close_rows.extend(rows)
                        first = rows[0]
                        if any(
                            rows[row_index]["fill_timestamp"]
                            <= rows[row_index - 1]["fill_timestamp"]
                            for row_index in range(1, len(rows))
                        ):
                            return "open_position_close_fill_time_not_strictly_increasing"
                        if any(
                            row["order_status"] != first["order_status"]
                            or row["order_quantity"] != first["order_quantity"]
                            or row["filled_quantity"] != first["filled_quantity"]
                            or row["order_average_fill_price"] != first["order_average_fill_price"]
                            or row["order_side"] != first["order_side"]
                            for row in rows
                        ):
                            return "open_position_close_order_snapshot_inconsistent"
                        order_quantity = first["order_quantity"]
                        order_filled = first["filled_quantity"]
                        order_status = first["order_status"]
                        if (
                            not is_finite_number(order_quantity)
                            or order_quantity <= 0
                            or not is_finite_number(order_filled)
                            or order_filled <= 0
                            or order_filled > order_quantity + 1e-12
                            or not is_finite_number(first["order_average_fill_price"])
                            or first["order_average_fill_price"] <= 0
                        ):
                            return "open_position_close_order_totals_invalid"
                        group_quantity = math.fsum(row["fill_quantity"] for row in rows)
                        group_notional = math.fsum(
                            row["fill_quantity"] * row["fill_price"] for row in rows
                        )
                        group_fee = math.fsum(row["fee"] for row in rows)
                        if (
                            not math.isclose(
                                group_quantity, order_filled,
                                rel_tol=1e-9, abs_tol=1e-12,
                            )
                            or not math.isclose(
                                group_notional / group_quantity,
                                first["order_average_fill_price"],
                                rel_tol=1e-8, abs_tol=1e-8,
                            )
                        ):
                            return "open_position_close_order_fill_aggregate_mismatch"
                        filled_events = [
                            row for row in rows if row["to_status"] == "FILLED"
                        ]
                        if order_status == "FILLED":
                            if (
                                not math.isclose(
                                    order_filled, order_quantity,
                                    rel_tol=1e-9, abs_tol=1e-12,
                                )
                                or len(filled_events) != 1
                                or filled_events[0]["event_id"] != rows[-1]["event_id"]
                            ):
                                return "open_position_filled_close_order_evidence_invalid"
                        elif order_status == "CANCELLED":
                            if order_filled >= order_quantity - 1e-12 or filled_events:
                                return "open_position_cancelled_close_order_evidence_invalid"
                        elif order_status in {"PARTIALLY_FILLED", "CANCEL_PENDING"}:
                            if order_filled >= order_quantity - 1e-12 or filled_events:
                                return "open_position_active_close_order_evidence_invalid"
                            active_order_ids.add(order_id)
                        for row in rows:
                            total_gross += (
                                (row["fill_price"] - position_state["entry_price"])
                                * row["fill_quantity"]
                                if side == "long"
                                else (position_state["entry_price"] - row["fill_price"])
                                * row["fill_quantity"]
                            )
                        total_quantity += group_quantity
                        total_fee += group_fee

                    if (
                        len(active_order_ids) > 1
                        or not math.isclose(
                            total_quantity, position_state["realized_quantity"],
                            rel_tol=1e-9, abs_tol=1e-12,
                        )
                        or not math.isclose(
                            total_gross, position_state["realized_gross_pnl"],
                            rel_tol=1e-8, abs_tol=1e-8,
                        )
                        or not math.isclose(
                            total_fee, position_state["realized_exit_fee"],
                            rel_tol=1e-8, abs_tol=1e-8,
                        )
                    ):
                        return "open_position_close_fill_totals_mismatch"

                    close_order_id = position_state.get("close_order_id")
                    close_order_filled = position_state["close_order_filled_quantity"]
                    if close_order_id is None:
                        if close_order_filled > 1e-12 or active_order_ids:
                            return "open_position_active_close_order_identity_missing"
                    else:
                        if (
                            not isinstance(close_order_id, str)
                            or not close_order_id.strip()
                            or (
                                active_order_ids
                                and active_order_ids != {close_order_id}
                            )
                        ):
                            return "open_position_active_close_order_identity_mismatch"
                        order = db.execute(
                            """SELECT o.symbol, o.side, o.quantity, o.filled_quantity,
                                      o.status, i.intent_type, i.payload_json
                               FROM paper_orders o
                               JOIN paper_order_intents i ON i.order_id=o.order_id
                               WHERE o.order_id=? AND i.account_key=?""",
                            (close_order_id, key),
                        ).fetchone()
                        if order is None:
                            return "open_position_active_close_order_missing"
                        try:
                            intent = _load_strict_json(order["payload_json"])
                        except (TypeError, ValueError):
                            return "open_position_active_close_order_intent_invalid"
                        if (
                            not is_finite_number(order["quantity"])
                            or order["quantity"] <= 0
                            or not is_finite_number(order["filled_quantity"])
                            or order["filled_quantity"] < 0
                            or order["filled_quantity"] > order["quantity"] + 1e-12
                            or order["symbol"] != symbol
                            or order["side"] != ("SELL" if side == "long" else "BUY")
                            or order["status"] not in {
                                "SUBMITTED", "PARTIALLY_FILLED", "CANCEL_PENDING",
                            }
                            or order["intent_type"] != "CLOSE"
                            or not isinstance(intent, dict)
                            or intent.get("intent_type") != "CLOSE"
                            or intent.get("symbol") != symbol
                            or intent.get("side") != side
                            or intent.get("position_identity") != position_id
                            or not is_finite_number(intent.get("quantity"))
                            or not math.isclose(
                                intent["quantity"], order["quantity"],
                                rel_tol=1e-9, abs_tol=1e-12,
                            )
                            or not math.isclose(
                                order["filled_quantity"], close_order_filled,
                                rel_tol=1e-9, abs_tol=1e-12,
                            )
                        ):
                            return "open_position_active_close_order_state_mismatch"
                        if close_order_id not in active_order_ids and close_order_filled > 1e-12:
                            return "open_position_close_order_fill_evidence_missing"
                    return all_close_rows

                position_timelines = []
                for index, trade in enumerate(history):
                    if not isinstance(trade, dict):
                        return pause(f"history_{index}_not_mapping")
                    open_version = trade.get("funding_ledger_version_at_open")
                    open_cashflow = trade.get("cumulative_funding_cashflow_at_open")
                    close_version = trade.get("funding_ledger_version_at_close")
                    close_cashflow = trade.get("cumulative_funding_cashflow_at_close")
                    close_event_id = trade.get("close_fill_event_id")
                    close_time_basis = trade.get("close_fill_time_basis")
                    entry_order_id = trade.get("entry_order_id")
                    close_order_id = trade.get("close_order_id")
                    position_id = trade.get("position_id")
                    symbol = trade.get("symbol")
                    if (
                        open_version is None or open_cashflow is None
                        or close_version is None or close_cashflow is None
                        or not isinstance(entry_order_id, str) or not entry_order_id.strip()
                        or not isinstance(close_order_id, str) or not close_order_id.strip()
                        or not isinstance(position_id, str) or not position_id.strip()
                        or not isinstance(symbol, str) or not symbol
                        or not isinstance(close_event_id, str) or not close_event_id.strip()
                        or close_time_basis != "paper_engine_event_time_seconds"
                    ):
                        return pause(f"history_{index}_missing_verified_anchor_or_fill_identity")

                    open_rows = fetch_fill(entry_order_id, symbol)
                    if len(open_rows) != 1:
                        return pause(f"history_{index}_open_fill_evidence_not_unique")
                    open_intent = validate_fill(open_rows[0], "OPEN")
                    if (
                        open_intent is None
                        or (
                            trade.get("side") is not None
                            and open_intent.get("side") != trade.get("side")
                        )
                    ):
                        return pause(f"history_{index}_open_fill_evidence_invalid")
                    open_time = open_rows[0]["fill_timestamp"]
                    reason = verify_prefix(
                        open_version, open_cashflow, open_time, f"history_{index}_open"
                    )
                    if reason:
                        return pause(reason)

                    if trade.get("side") not in {"long", "short"}:
                        return pause(f"history_{index}_side_invalid")
                    close_replay = replay_closed_trade_fills(
                        trade, position_id, symbol, trade["side"], open_time,
                        open_rows[0], close_order_id, close_event_id,
                    )
                    if isinstance(close_replay, str):
                        return pause(f"history_{index}_{close_replay}")
                    close_time = close_replay["close_time"]
                    position_timelines.append({
                        "position_id": position_id,
                        "symbol": symbol,
                        "side": trade["side"],
                        "open_time": open_time,
                        "close_time": close_time,
                        "initial_quantity": open_rows[0]["fill_quantity"],
                        "close_fills": close_replay["close_fills"],
                    })
                    reason = verify_prefix(
                        close_version, close_cashflow, close_time, f"history_{index}_close"
                    )
                    if reason:
                        return pause(reason)
                    if close_version < open_version:
                        return pause(f"history_{index}_ledger_version_regressed")

                if position is not None:
                    open_version = position.get("funding_ledger_version_at_open")
                    open_cashflow = position.get("cumulative_funding_cashflow_at_open")
                    entry_order_id = position.get("entry_order_id")
                    position_id = position.get("position_id")
                    symbol = position.get("symbol")
                    if (
                        open_version is None or open_cashflow is None
                        or not isinstance(position_id, str) or not position_id.strip()
                        or position.get("side") not in {"long", "short"}
                        or not isinstance(entry_order_id, str) or not entry_order_id.strip()
                        or not isinstance(symbol, str) or not symbol
                    ):
                        return pause("open_position_missing_verified_open_anchor")
                    open_rows = fetch_fill(entry_order_id, symbol)
                    if len(open_rows) != 1:
                        return pause("open_position_open_fill_evidence_not_unique")
                    open_intent = validate_fill(open_rows[0], "OPEN")
                    if (
                        open_intent is None
                        or open_intent.get("side") != position.get("side")
                    ):
                        return pause("open_position_open_fill_evidence_invalid")
                    reason = verify_prefix(
                        open_version, open_cashflow, open_rows[0]["fill_timestamp"],
                        "open_position",
                    )
                    if reason:
                        return pause(reason)
                    close_fills = replay_open_position_close_fills(
                        position, position_id, symbol,
                        position.get("side"), open_rows[0]["fill_timestamp"],
                        open_rows[0],
                    )
                    if isinstance(close_fills, str):
                        return pause(close_fills)
                    position_timelines.append({
                        "position_id": position_id,
                        "symbol": symbol,
                        "side": position["side"],
                        "open_time": open_rows[0]["fill_timestamp"],
                        "close_time": None,
                        "initial_quantity": open_rows[0]["fill_quantity"],
                        "close_fills": close_fills,
                    })

                ordered_timelines = sorted(
                    position_timelines, key=lambda item: item["open_time"]
                )
                for timeline_index in range(1, len(ordered_timelines)):
                    previous_timeline = ordered_timelines[timeline_index - 1]
                    next_timeline = ordered_timelines[timeline_index]
                    if (
                        previous_timeline["close_time"] is None
                        or next_timeline["open_time"] <= previous_timeline["close_time"]
                    ):
                        return pause("funding_position_timelines_overlap_or_touch")

                for event in entries:
                    if (
                        not is_finite_number(event["event_created_at"])
                        or event["event_created_at"] <= 0
                    ):
                        return pause("funding_event_creation_timestamp_invalid")
                    event_second = event["funding_timestamp_ms"] // 1000
                    signed_quantity = parse_amount(
                        event["signed_position_quantity"],
                        "资金费事件持仓数量",
                    )
                    active_timelines = []
                    for timeline in position_timelines:
                        open_second = int(timeline["open_time"])
                        close_time = timeline["close_time"]
                        close_second = int(close_time) if close_time is not None else None
                        if event_second == open_second or (
                            close_second is not None and event_second == close_second
                        ):
                            return pause("funding_event_shares_open_or_final_close_second")
                        for fill in timeline["close_fills"]:
                            if event_second == int(fill["fill_timestamp"]):
                                return pause("funding_event_shares_partial_close_second")
                        if timeline["symbol"] == event["symbol"] and (
                            event_second > open_second
                            and (close_second is None or event_second < close_second)
                        ):
                            active_timelines.append(timeline)

                    all_active = [
                        timeline for timeline in position_timelines
                        if event_second > int(timeline["open_time"])
                        and (
                            timeline["close_time"] is None
                            or event_second < int(timeline["close_time"])
                        )
                    ]
                    if len(all_active) > 1 or len(active_timelines) > 1:
                        return pause("funding_event_overlapping_position_timelines")
                    expected_quantity = Decimal("0")
                    if active_timelines:
                        timeline = active_timelines[0]
                        remaining_quantity = parse_amount(
                            timeline["initial_quantity"],
                            "历史开仓成交数量",
                        )
                        for fill in timeline["close_fills"]:
                            if int(fill["fill_timestamp"]) < event_second:
                                remaining_quantity = _decimal_add_exact(
                                    remaining_quantity,
                                    parse_amount(
                                        fill["fill_quantity"],
                                        "部分平仓成交数量",
                                    ).copy_negate(),
                                )
                        if remaining_quantity <= 0:
                            return pause("funding_event_position_quantity_replay_nonpositive")
                        expected_quantity = (
                            remaining_quantity.copy_negate()
                            if timeline["side"] == "short"
                            else remaining_quantity
                        )
                    if not math.isclose(
                        float(signed_quantity), float(expected_quantity),
                        rel_tol=1e-9, abs_tol=1e-12,
                    ):
                        return pause("funding_event_signed_position_quantity_mismatch")
                    later_fill = db.execute(
                        """SELECT event_id FROM paper_fill_evidence
                           WHERE account_key=?
                             AND CAST(fill_timestamp AS INTEGER)>?
                             AND created_at<=?
                           LIMIT 1""",
                        (key, event_second, event["event_created_at"]),
                    ).fetchone()
                    if later_fill is not None:
                        return pause("funding_event_arrived_after_later_paper_fill")

                db.commit()
                return {
                    "account_key": key,
                    "status": "healthy",
                    "ledger_version": head["ledger_version"],
                    "cumulative_cashflow": head["cumulative_cashflow"],
                    "verified_history_rows": len(history),
                    "verified_open_position": position is not None,
                }
            except Exception:
                db.rollback()
                raise

    def get_funding_ledger_state(self, account_key: str) -> dict[str, Any] | None:
        """读取账户级资金费账本版本与累计现金流。"""
        key = self._account_key(account_key)
        with self._connect() as db:
            row = db.execute(
                "SELECT account_key, ledger_version, cumulative_cashflow, status, updated_at "
                "FROM paper_funding_ledger_accounts WHERE account_key=?",
                (key,),
            ).fetchone()
        return dict(row) if row is not None else None


    def mark_funding_ledger_reconciliation_required(
        self, account_key: str
    ) -> dict[str, Any]:
        """Fail closed: pause an account funding ledger and all its cursors."""
        key = self._account_key(account_key)
        now = time.time()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                ledger = db.execute(
                    "SELECT ledger_version, status FROM paper_funding_ledger_accounts "
                    "WHERE account_key=?",
                    (key,),
                ).fetchone()
                if ledger is None:
                    prior_event_count = db.execute(
                        "SELECT COUNT(*) FROM paper_funding_events WHERE account_key=?",
                        (key,),
                    ).fetchone()[0]
                    if prior_event_count:
                        raise RuntimeError(
                            "账户存在资金费事件但账本head缺失，不能安全标记对账状态"
                        )
                    db.execute(
                        "INSERT INTO paper_funding_ledger_accounts "
                        "(account_key, ledger_version, cumulative_cashflow, status, updated_at) "
                        "VALUES (?, 0, '0', 'reconciliation_required', ?)",
                        (key, now),
                    )
                    ledger_version = 0
                else:
                    ledger_version = ledger["ledger_version"]
                    db.execute(
                        "UPDATE paper_funding_ledger_accounts "
                        "SET status='reconciliation_required', updated_at=? "
                        "WHERE account_key=?",
                        (now, key),
                    )
                cursor_count = db.execute(
                    "UPDATE paper_funding_cursors "
                    "SET status='reconciliation_required', updated_at=? "
                    "WHERE account_key=?",
                    (now, key),
                ).rowcount
                db.commit()
                return {
                    "account_key": key,
                    "ledger_version": ledger_version,
                    "status": "reconciliation_required",
                    "updated_cursors": cursor_count,
                }
            except Exception:
                db.rollback()
                raise

    def list_funding_ledger_entries(self, account_key: str) -> list[dict[str, Any]]:
        """按严格递增账户账本版本读取不可变资金费事件锚点。"""
        key = self._account_key(account_key)
        with self._connect() as db:
            rows = db.execute(
                "SELECT e.event_id, e.account_key, e.ledger_version, "
                "e.cumulative_cashflow, f.symbol, f.funding_timestamp_ms, "
                "f.cashflow FROM paper_funding_ledger_entries e "
                "JOIN paper_funding_events f ON f.event_id=e.event_id "
                "WHERE e.account_key=? ORDER BY e.ledger_version",
                (key,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_funding_cursor(self, account_key: str, symbol: str) -> dict[str, Any] | None:
        key = self._account_key(account_key)
        if not isinstance(symbol, str) or not symbol or symbol != symbol.upper():
            raise ValueError("资金费symbol必须是大写交易对")
        with self._connect() as db:
            row = db.execute(
                "SELECT last_funding_timestamp_ms, status, updated_at "
                "FROM paper_funding_cursors WHERE account_key=? AND symbol=?",
                (key, symbol),
            ).fetchone()
        return dict(row) if row is not None else None

    def get_funding_event(self, event_id: str) -> dict[str, Any] | None:
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("资金费event_id无效")
        with self._connect() as db:
            row = db.execute(
                "SELECT event_id, account_key, symbol, funding_timestamp_ms, funding_rate, "
                "mark_price, signed_position_quantity, cashflow, created_at "
                "FROM paper_funding_events WHERE event_id=?",
                (event_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    def commit_account_fill(
        self,
        account_key: str,
        account_state: dict[str, Any],
        *,
        expected_account_version: int,
        order_id: str,
        expected_order_version: int,
        filled_quantity: float,
        average_fill_price: float,
        event_id: str,
        event_time: float | None = None,
        lease_owner_id: str | None = None,
        fill_fee: float | None = None,
        unified_pyramid_ledger=None,
        unified_pyramid_fill: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """同一SQLite事务内提交账户/订单、逐笔证据与统一组合金字塔成交。"""
        key = self._account_key(account_key)
        payload = self._account_payload(account_state)
        if not isinstance(order_id, str) or not order_id.strip():
            raise ValueError("order_id 无效")
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("event_id 无效")
        for version in (expected_account_version, expected_order_version):
            if isinstance(version, bool) or not isinstance(version, int) or version < 0:
                raise ValueError("账户或订单版本号无效")
        fill_qty = _number(filled_quantity, "filled_quantity")
        fill_price = _number(average_fill_price, "average_fill_price")
        timestamp = time.time() if event_time is None else _number(event_time, "event_time", allow_zero=True)
        fee_value = None if fill_fee is None else _number(fill_fee, "fill_fee", allow_zero=True)
        if (unified_pyramid_ledger is None) != (unified_pyramid_fill is None):
            raise ValueError("unified_pyramid_ledger and unified_pyramid_fill must be provided together")
        if unified_pyramid_fill is not None:
            if not isinstance(unified_pyramid_fill, dict):
                raise ValueError("unified_pyramid_fill must be a mapping")
            unified_db_path = getattr(
                getattr(unified_pyramid_ledger, "ledger", None), "database_path", None
            )
            if (not isinstance(unified_db_path, (str, Path))
                    or os.path.realpath(str(unified_db_path)) != os.path.realpath(self.database_path)):
                raise ValueError("paper order and unified pyramid ledgers must share one SQLite database")
            try:
                unified_quantity = float(unified_pyramid_fill.get("quantity", -1))
                unified_price = float(unified_pyramid_fill.get("price", -1))
            except (TypeError, ValueError):
                raise ValueError("unified pyramid fill quantity/price invalid")
            if (unified_pyramid_fill.get("event_id") != event_id
                    or unified_pyramid_fill.get("fill_id") != event_id
                    or not math.isclose(unified_quantity, fill_qty, rel_tol=1e-9, abs_tol=1e-12)
                    or not math.isclose(unified_price, fill_price, rel_tol=1e-9, abs_tol=1e-12)):
                raise ValueError("unified pyramid fill must match the paper fill event, quantity and price")
        # The account snapshot is a result of the immutable fill event, not part
        # of its identity; exclude it so post-commit crash replay remains idempotent.
        digest_payload = {
            "account_key": key, "order_id": order_id,
            "filled_quantity": fill_qty, "average_fill_price": fill_price,
            "unified_pyramid_fill": (
                _load_strict_json(json.dumps(unified_pyramid_fill, sort_keys=True))
                if unified_pyramid_fill is not None else None
            ),
        }
        if fee_value is not None:
            digest_payload["fill_fee"] = fee_value
        digest = hashlib.sha256(
            json.dumps(digest_payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._assert_account_lease(db, key, lease_owner_id, timestamp)
                self._assert_order_account(db, order_id, key)
                prior = db.execute(
                    "SELECT payload_hash, order_id FROM paper_order_events WHERE event_id=?",
                    (event_id,),
                ).fetchone()
                if prior is not None:
                    if prior["payload_hash"] != digest or prior["order_id"] != order_id:
                        raise ValueError("event_id 已被不同原子结算内容使用")
                    account = db.execute(
                        "SELECT version, payload_json FROM paper_account_snapshots WHERE account_key=?",
                        (key,),
                    ).fetchone()
                    order_row = db.execute(
                        "SELECT * FROM paper_orders WHERE order_id=?", (order_id,)
                    ).fetchone()
                    if account is None or order_row is None or order_row["status"] != "FILLED":
                        raise RuntimeError("幂等结算记录与当前账户/订单状态不一致")
                    try:
                        account_state = _load_strict_json(account["payload_json"])
                    except (TypeError, ValueError) as error:
                        raise RuntimeError("幂等结算对应的账户快照损坏") from error
                    if not isinstance(account_state, dict):
                        raise RuntimeError("幂等结算对应的账户快照格式无效")
                    db.commit()
                    return {
                        "account_version": account["version"],
                        "account_state": account_state,
                        "order": self._from_row(order_row),
                        "idempotent_replay": True,
                    }

                account = db.execute(
                    "SELECT version, payload_json FROM paper_account_snapshots WHERE account_key=?",
                    (key,),
                ).fetchone()
                actual_account_version = account["version"] if account else 0
                if actual_account_version != expected_account_version:
                    raise RuntimeError("模拟账户版本冲突，原子成交未提交")
                order_row = db.execute(
                    "SELECT * FROM paper_orders WHERE order_id=?", (order_id,)
                ).fetchone()
                if order_row is None:
                    raise KeyError(f"订单不存在：{order_id}")
                old = self._from_row(order_row)
                if old.version != expected_order_version:
                    raise RuntimeError("订单版本冲突，原子成交未提交")
                if old.status != "SUBMITTED":
                    raise RuntimeError("仅SUBMITTED订单允许首次原子成交")
                if not math.isclose(fill_qty, old.quantity, rel_tol=1e-9, abs_tol=1e-12):
                    raise ValueError("当前原子开仓成交必须等于完整订单数量")
                if timestamp < old.updated_at:
                    raise ValueError("成交事件时间早于订单更新时间")

                unified_result = self._apply_unified_pyramid_fill_in_transaction(
                    db, order_id=order_id, event_id=event_id,
                    fill_quantity=fill_qty, fill_price=fill_price, event_time=timestamp,
                    unified_pyramid_ledger=unified_pyramid_ledger,
                    unified_pyramid_fill=unified_pyramid_fill,
                )

                new_account_version = actual_account_version + 1
                if account is None:
                    db.execute(
                        "INSERT INTO paper_account_snapshots(account_key, version, payload_json, updated_at) VALUES (?, ?, ?, ?)",
                        (key, new_account_version, payload, timestamp),
                    )
                else:
                    db.execute(
                        "UPDATE paper_account_snapshots SET version=?, payload_json=?, updated_at=? WHERE account_key=? AND version=?",
                        (new_account_version, payload, timestamp, key, actual_account_version),
                    )
                updated_count = db.execute(
                    """UPDATE paper_orders SET status='FILLED', filled_quantity=?,
                       average_fill_price=?, updated_at=?, version=version+1,
                       rejection_reason=NULL WHERE order_id=? AND version=? AND status='SUBMITTED'""",
                    (fill_qty, fill_price, timestamp, order_id, expected_order_version),
                ).rowcount
                if updated_count != 1:
                    raise RuntimeError("订单CAS冲突，原子成交未提交")
                db.execute(
                    """INSERT INTO paper_order_events
                       (event_id, order_id, payload_hash, from_status, to_status, created_at)
                       VALUES (?, ?, ?, 'SUBMITTED', 'FILLED', ?)""",
                    (event_id, order_id, digest, timestamp),
                )
                intent_row = db.execute(
                    "SELECT payload_json FROM paper_order_intents WHERE order_id=? AND account_key=?",
                    (order_id, key),
                ).fetchone()
                if intent_row is None:
                    raise RuntimeError("完整成交对应的订单intent不存在，拒绝写入证据")
                decoded_intent = _load_strict_json(intent_row["payload_json"])
                if not isinstance(decoded_intent, dict):
                    raise RuntimeError("完整成交对应的订单intent损坏，拒绝写入证据")
                decision_context = {
                    name: decoded_intent.get(name)
                    for name in (
                        "decision_timestamp", "decision_timestamp_unit",
                        "arrival_mid_price", "market_regime", "market_regime_version",
                        "orderbook_snapshot_timestamp", "orderbook_snapshot_timestamp_unit",
                        "orderbook_snapshot_age_ms", "spread_bps",
                        "bid_depth_usdt", "ask_depth_usdt",
                        "decision_context_version",
                    )
                }
                db.execute(
                    """INSERT INTO paper_fill_evidence
                       (event_id, order_id, account_key, fill_quantity, fill_price,
                        fee, fill_timestamp, decision_context_json, fill_time_basis, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        event_id, order_id, key, fill_qty, fill_price, fee_value,
                        timestamp,
                        json.dumps(decision_context, sort_keys=True, separators=(",", ":"), allow_nan=False),
                        "paper_engine_event_time_seconds",
                        time.time(),
                    ),
                )
                current_state = _load_strict_json(payload)
                previous_state = (
                    _load_strict_json(account["payload_json"])
                    if account is not None else {"position": None}
                )
                if (
                    current_state.get("position") is None
                    and previous_state.get("position") is not None
                    and decoded_intent.get("intent_type") != "CLOSE"
                ):
                    raise RuntimeError("持仓被清空但缺少有效CLOSE intent，拒绝提交最终平仓")
                if decoded_intent.get("intent_type") == "OPEN":
                    self._attach_open_funding_anchor_in_transaction(
                        db, account_key=key, symbol=old.symbol,
                        order_id=order_id, event_id=event_id,
                        previous_state=previous_state, current_state=current_state,
                    )
                    payload = json.dumps(
                        current_state, sort_keys=True, separators=(",", ":"), allow_nan=False
                    )
                    db.execute(
                        "UPDATE paper_account_snapshots SET payload_json=? WHERE account_key=? AND version=?",
                        (payload, key, new_account_version),
                    )
                if decoded_intent.get("intent_type") == "CLOSE" and current_state.get("position") is None:
                    if account is None:
                        raise RuntimeError("最终平仓缺少原账户快照，要求对账")
                    close_evidence = self._verify_final_close_fill_evidence_in_transaction(
                        db, account_key=key, symbol=old.symbol,
                        order_id=order_id, event_id=event_id,
                        previous_state=previous_state, current_state=current_state,
                    )
                    self._attach_final_close_funding_anchor_in_transaction(
                        db, account_key=key, order_id=order_id, event_id=event_id,
                        previous_state=previous_state, current_state=current_state,
                        close_evidence=close_evidence,
                    )
                    payload = json.dumps(
                        current_state, sort_keys=True, separators=(",", ":"), allow_nan=False
                    )
                    db.execute(
                        "UPDATE paper_account_snapshots SET payload_json=? WHERE account_key=? AND version=?",
                        (payload, key, new_account_version),
                    )
                updated_order = db.execute(
                    "SELECT * FROM paper_orders WHERE order_id=?", (order_id,)
                ).fetchone()
                db.commit()
                return {
                    "account_version": new_account_version,
                    "account_state": _load_strict_json(payload),
                    "order": self._from_row(updated_order),
                    "idempotent_replay": False,
                    "unified_pyramid": (
                        {"status": unified_result["status"],
                         "risk_snapshot_hash": unified_result.get("risk_snapshot_hash")}
                        if unified_result is not None else None
                    ),
                }
            except Exception:
                db.rollback()
                raise

    def commit_account_partial_fill(
        self,
        account_key: str,
        account_state: dict[str, Any],
        *,
        expected_account_version: int,
        order_id: str,
        expected_order_version: int,
        fill_quantity: float,
        fill_price: float,
        event_id: str,
        event_time: float | None = None,
        lease_owner_id: str | None = None,
        fill_fee: float | None = None,
        unified_pyramid_ledger=None,
        unified_pyramid_fill: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """同一SQLite事务内提交账户/订单成交；可选联动统一组合金字塔账本。"""
        key = self._account_key(account_key)
        payload = self._account_payload(account_state)
        if not isinstance(order_id, str) or not order_id.strip():
            raise ValueError("order_id 无效")
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("event_id 无效")
        for version in (expected_account_version, expected_order_version):
            if isinstance(version, bool) or not isinstance(version, int) or version < 0:
                raise ValueError("账户或订单版本号无效")
        increment = _number(fill_quantity, "fill_quantity")
        price = _number(fill_price, "fill_price")
        timestamp = time.time() if event_time is None else _number(event_time, "event_time", allow_zero=True)
        fee_value = None if fill_fee is None else _number(fill_fee, "fill_fee", allow_zero=True)
        if (unified_pyramid_ledger is None) != (unified_pyramid_fill is None):
            raise ValueError("unified_pyramid_ledger and unified_pyramid_fill must be provided together")
        if unified_pyramid_fill is not None:
            if not isinstance(unified_pyramid_fill, dict):
                raise ValueError("unified_pyramid_fill must be a mapping")
            unified_db_path = getattr(
                getattr(unified_pyramid_ledger, "ledger", None), "database_path", None
            )
            if (not isinstance(unified_db_path, (str, Path))
                    or os.path.realpath(str(unified_db_path)) != os.path.realpath(self.database_path)):
                raise ValueError("paper order and unified pyramid ledgers must share one SQLite database")
            try:
                unified_quantity = float(unified_pyramid_fill.get("quantity", -1))
                unified_price = float(unified_pyramid_fill.get("price", -1))
            except (TypeError, ValueError):
                raise ValueError("unified pyramid fill quantity/price invalid")
            if (unified_pyramid_fill.get("event_id") != event_id
                    or unified_pyramid_fill.get("fill_id") != event_id
                    or not math.isclose(unified_quantity, increment, rel_tol=1e-9, abs_tol=1e-12)
                    or not math.isclose(unified_price, price, rel_tol=1e-9, abs_tol=1e-12)):
                raise ValueError("unified pyramid fill must match the paper fill event, quantity and price")
        # 幂等身份只由不可变成交事件决定。账户快照是事件的结果；
        # 将快照纳入指纹会导致“DB已提交、进程未更新内存”后的重放被误判为冲突。
        digest_payload = {
            "account_key": key,
            "order_id": order_id,
            "fill_quantity": increment,
            "fill_price": price,
            "fill_fee": fee_value,
        }
        if unified_pyramid_fill is not None:
            digest_payload["unified_pyramid_fill"] = _load_strict_json(
                json.dumps(unified_pyramid_fill, sort_keys=True)
            )
        digest = hashlib.sha256(
            json.dumps(digest_payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._assert_account_lease(db, key, lease_owner_id, timestamp)
                self._assert_order_account(db, order_id, key)
                prior = db.execute(
                    "SELECT payload_hash, order_id FROM paper_order_events WHERE event_id=?",
                    (event_id,),
                ).fetchone()
                if prior is not None:
                    if prior["payload_hash"] != digest or prior["order_id"] != order_id:
                        raise ValueError("event_id 已被不同账户增量成交内容使用")
                    account = db.execute(
                        "SELECT version, payload_json FROM paper_account_snapshots WHERE account_key=?",
                        (key,),
                    ).fetchone()
                    row = db.execute(
                        "SELECT * FROM paper_orders WHERE order_id=?", (order_id,)
                    ).fetchone()
                    if account is None or row is None:
                        raise RuntimeError("幂等成交记录缺少账户或订单")
                    try:
                        account_state = _load_strict_json(account["payload_json"])
                    except (TypeError, ValueError) as error:
                        raise RuntimeError("幂等成交对应的账户快照损坏") from error
                    if not isinstance(account_state, dict):
                        raise RuntimeError("幂等成交对应的账户快照格式无效")
                    db.commit()
                    return {
                        "account_version": account["version"],
                        "account_state": account_state,
                        "order": self._from_row(row),
                        "idempotent_replay": True,
                    }

                account = db.execute(
                    "SELECT version, payload_json FROM paper_account_snapshots WHERE account_key=?",
                    (key,),
                ).fetchone()
                actual_account_version = account["version"] if account else 0
                if actual_account_version != expected_account_version:
                    raise RuntimeError("模拟账户版本冲突，增量成交未提交")

                row = db.execute(
                    "SELECT * FROM paper_orders WHERE order_id=?", (order_id,)
                ).fetchone()
                if row is None:
                    raise KeyError(f"订单不存在：{order_id}")
                old = self._from_row(row)
                if old.version != expected_order_version:
                    raise RuntimeError("订单版本冲突，增量成交未提交")
                if old.status not in {"SUBMITTED", "PARTIALLY_FILLED", "CANCEL_PENDING"}:
                    raise ValueError("当前订单状态不允许账户增量成交")
                if timestamp < old.updated_at:
                    raise ValueError("成交事件时间早于订单更新时间")

                cumulative = old.filled_quantity + increment
                if cumulative > old.quantity and not math.isclose(
                    cumulative, old.quantity, rel_tol=1e-9, abs_tol=1e-12
                ):
                    raise ValueError("累计成交量不能超过订单数量")
                if math.isclose(cumulative, old.quantity, rel_tol=1e-9, abs_tol=1e-12):
                    cumulative = old.quantity
                    target = "FILLED"
                elif old.status == "CANCEL_PENDING":
                    target = "CANCEL_PENDING"
                else:
                    target = "PARTIALLY_FILLED"

                prior_notional = (
                    old.filled_quantity * old.average_fill_price
                    if old.filled_quantity > 0 else 0.0
                )
                average_price = (prior_notional + increment * price) / cumulative
                if not math.isfinite(average_price) or average_price <= 0:
                    raise ValueError("累计成交均价无效")

                unified_result = self._apply_unified_pyramid_fill_in_transaction(
                    db, order_id=order_id, event_id=event_id,
                    fill_quantity=increment, fill_price=price, event_time=timestamp,
                    unified_pyramid_ledger=unified_pyramid_ledger,
                    unified_pyramid_fill=unified_pyramid_fill,
                )

                new_account_version = actual_account_version + 1
                if account is None:
                    db.execute(
                        "INSERT INTO paper_account_snapshots(account_key, version, payload_json, updated_at) VALUES (?, ?, ?, ?)",
                        (key, new_account_version, payload, timestamp),
                    )
                else:
                    changed = db.execute(
                        """UPDATE paper_account_snapshots SET version=?, payload_json=?, updated_at=?
                           WHERE account_key=? AND version=?""",
                        (new_account_version, payload, timestamp, key, actual_account_version),
                    ).rowcount
                    if changed != 1:
                        raise RuntimeError("账户快照CAS冲突")

                changed = db.execute(
                    """UPDATE paper_orders SET status=?, filled_quantity=?, average_fill_price=?,
                       updated_at=?, version=version+1
                       WHERE order_id=? AND version=?""",
                    (target, cumulative, average_price, timestamp, order_id, expected_order_version),
                ).rowcount
                if changed != 1:
                    raise RuntimeError("订单CAS冲突，账户增量成交未提交")
                db.execute(
                    """INSERT INTO paper_order_events
                       (event_id, order_id, payload_hash, from_status, to_status, created_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (event_id, order_id, digest, old.status, target, timestamp),
                )
                intent_row = db.execute(
                    "SELECT payload_json FROM paper_order_intents WHERE order_id=? AND account_key=?",
                    (order_id, key),
                ).fetchone()
                decision_context = {}
                if intent_row is not None:
                    try:
                        decoded_intent = _load_strict_json(intent_row["payload_json"])
                        if isinstance(decoded_intent, dict):
                            decision_context = {
                                name: decoded_intent.get(name)
                                for name in (
                                    "decision_timestamp", "decision_timestamp_unit",
                                    "arrival_mid_price", "market_regime", "market_regime_version",
                                    "orderbook_snapshot_timestamp", "orderbook_snapshot_timestamp_unit",
                                    "orderbook_snapshot_age_ms", "spread_bps",
                                    "bid_depth_usdt", "ask_depth_usdt",
                                    "decision_context_version",
                                )
                            }
                    except (TypeError, ValueError):
                        raise RuntimeError("成交对应的决策intent损坏，拒绝写入证据")
                db.execute(
                    """INSERT INTO paper_fill_evidence
                       (event_id, order_id, account_key, fill_quantity, fill_price,
                        fee, fill_timestamp, decision_context_json, fill_time_basis, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        event_id, order_id, key, increment, price, fee_value,
                        timestamp,
                        json.dumps(decision_context, sort_keys=True, separators=(",", ":"), allow_nan=False),
                        "paper_engine_event_time_seconds",
                        time.time(),
                    ),
                )
                current_state = _load_strict_json(payload)
                if current_state.get("position") is None and account is not None:
                    previous_state = _load_strict_json(account["payload_json"])
                    if not isinstance(previous_state, dict):
                        raise RuntimeError("最终平仓前原账户快照格式无效，要求对账")
                    if previous_state.get("position") is not None:
                        if (
                            intent_row is None
                            or not isinstance(decoded_intent, dict)
                            or decoded_intent.get("intent_type") != "CLOSE"
                        ):
                            raise RuntimeError(
                                "持仓被清空但缺少有效CLOSE intent，拒绝提交最终平仓"
                            )
                        close_evidence = self._verify_final_close_fill_evidence_in_transaction(
                            db, account_key=key, symbol=old.symbol,
                            order_id=order_id, event_id=event_id,
                            previous_state=previous_state, current_state=current_state,
                        )
                        self._attach_final_close_funding_anchor_in_transaction(
                            db, account_key=key, order_id=order_id, event_id=event_id,
                            previous_state=previous_state, current_state=current_state,
                            close_evidence=close_evidence,
                        )
                        payload = json.dumps(
                            current_state, sort_keys=True, separators=(",", ":"), allow_nan=False
                        )
                        db.execute(
                            "UPDATE paper_account_snapshots SET payload_json=? WHERE account_key=? AND version=?",
                            (payload, key, new_account_version),
                        )
                elif (
                    current_state.get("position") is None
                    and intent_row is not None
                    and isinstance(decoded_intent, dict)
                    and decoded_intent.get("intent_type") == "CLOSE"
                ):
                    raise RuntimeError("最终平仓缺少原账户快照，要求对账")
                updated = db.execute(
                    "SELECT * FROM paper_orders WHERE order_id=?", (order_id,)
                ).fetchone()
                db.commit()
                return {
                    "account_version": new_account_version,
                    "account_state": _load_strict_json(payload),
                    "order": self._from_row(updated),
                    "idempotent_replay": False,
                    "unified_pyramid": (
                        {"status": unified_result["status"],
                         "risk_snapshot_hash": unified_result.get("risk_snapshot_hash")}
                        if unified_result is not None else None
                    ),
                }
            except Exception:
                db.rollback()
                raise

    def commit_account_cancel(
        self,
        account_key: str,
        account_state: dict[str, Any],
        *,
        expected_account_version: int,
        order_id: str,
        expected_order_version: int,
        event_id: str,
        event_time: float | None = None,
        lease_owner_id: str | None = None,
    ) -> dict[str, Any]:
        """同一SQLite事务提交账户快照、撤单终态和撤单事件。"""
        key = self._account_key(account_key)
        payload = self._account_payload(account_state)
        if not isinstance(order_id, str) or not order_id.strip():
            raise ValueError("order_id无效")
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("event_id无效")
        for version in (expected_account_version, expected_order_version):
            if isinstance(version, bool) or not isinstance(version, int) or version < 0:
                raise ValueError("账户或订单版本号无效")
        timestamp = time.time() if event_time is None else _number(event_time, "event_time", allow_zero=True)
        digest = hashlib.sha256(json.dumps({
            "account_key": key,
            "order_id": order_id,
            "status": "CANCELLED",
        }, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._assert_account_lease(db, key, lease_owner_id, timestamp)
                self._assert_order_account(db, order_id, key)
                prior = db.execute(
                    "SELECT payload_hash, order_id FROM paper_order_events WHERE event_id=?",
                    (event_id,),
                ).fetchone()
                if prior is not None:
                    if prior["payload_hash"] != digest or prior["order_id"] != order_id:
                        raise ValueError("撤单event_id已被不同内容使用")
                    account = db.execute(
                        "SELECT version, payload_json FROM paper_account_snapshots WHERE account_key=?",
                        (key,),
                    ).fetchone()
                    row = db.execute(
                        "SELECT * FROM paper_orders WHERE order_id=?", (order_id,)
                    ).fetchone()
                    if account is None or row is None or row["status"] != "CANCELLED":
                        raise RuntimeError("撤单幂等记录与当前账户/订单状态不一致")
                    try:
                        account_state = _load_strict_json(account["payload_json"])
                    except (TypeError, ValueError) as error:
                        raise RuntimeError("撤单幂等事件对应的账户快照损坏") from error
                    if not isinstance(account_state, dict):
                        raise RuntimeError("撤单幂等事件对应的账户快照格式无效")
                    db.commit()
                    return {
                        "account_version": account["version"],
                        "account_state": account_state,
                        "order": self._from_row(row),
                        "idempotent_replay": True,
                    }

                account = db.execute(
                    "SELECT version FROM paper_account_snapshots WHERE account_key=?",
                    (key,),
                ).fetchone()
                actual_account_version = account["version"] if account else 0
                if actual_account_version != expected_account_version:
                    raise RuntimeError("模拟账户版本冲突，原子撤单未提交")

                row = db.execute(
                    "SELECT * FROM paper_orders WHERE order_id=?", (order_id,)
                ).fetchone()
                if row is None:
                    raise KeyError(f"订单不存在：{order_id}")
                old = self._from_row(row)
                if old.version != expected_order_version or old.status != "CANCEL_PENDING":
                    raise RuntimeError("订单版本或撤单状态冲突，原子撤单未提交")
                if timestamp < old.updated_at:
                    raise ValueError("撤单事件时间早于订单更新时间")

                next_account_version = actual_account_version + 1
                if account is None:
                    db.execute(
                        """INSERT INTO paper_account_snapshots
                           (account_key, version, payload_json, updated_at)
                           VALUES (?, ?, ?, ?)""",
                        (key, next_account_version, payload, timestamp),
                    )
                else:
                    changed = db.execute(
                        """UPDATE paper_account_snapshots
                           SET version=?, payload_json=?, updated_at=?
                           WHERE account_key=? AND version=?""",
                        (next_account_version, payload, timestamp, key, actual_account_version),
                    ).rowcount
                    if changed != 1:
                        raise RuntimeError("账户快照CAS冲突")

                changed = db.execute(
                    """UPDATE paper_orders
                       SET status='CANCELLED', updated_at=?, version=version+1
                       WHERE order_id=? AND version=? AND status='CANCEL_PENDING'""",
                    (timestamp, order_id, expected_order_version),
                ).rowcount
                if changed != 1:
                    raise RuntimeError("订单撤单CAS冲突")
                db.execute(
                    """INSERT INTO paper_order_events
                       (event_id, order_id, payload_hash, from_status, to_status, created_at)
                       VALUES (?, ?, ?, 'CANCEL_PENDING', 'CANCELLED', ?)""",
                    (event_id, order_id, digest, timestamp),
                )
                updated = db.execute(
                    "SELECT * FROM paper_orders WHERE order_id=?", (order_id,)
                ).fetchone()
                db.commit()
                return {
                    "account_version": next_account_version,
                    "order": self._from_row(updated),
                    "idempotent_replay": False,
                }
            except Exception:
                db.rollback()
                raise

    def get_fill_event_replay(
        self, account_key: str, order_id: str, fill_quantity: float,
        fill_price: float, event_id: str, unified_pyramid_fill: dict[str, Any] | None = None,
        fill_fee: float | None = None,
    ) -> dict[str, Any] | None:
        """检查增量成交事件是否已提交，并原子读取对应账户快照。"""
        key = self._account_key(account_key)
        if not isinstance(order_id, str) or not order_id.strip():
            raise ValueError("order_id无效")
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("event_id无效")
        increment = _number(fill_quantity, "fill_quantity")
        price = _number(fill_price, "fill_price")
        digest_payload = {
            "account_key": key,
            "order_id": order_id,
            "fill_quantity": increment,
            "fill_price": price,
        }
        if fill_fee is not None:
            digest_payload["fill_fee"] = _number(fill_fee, "fill_fee", allow_zero=True)
        if unified_pyramid_fill is not None:
            digest_payload["unified_pyramid_fill"] = unified_pyramid_fill
        digest = hashlib.sha256(json.dumps(
            digest_payload, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        with self._connect() as db:
            # 同一只读事务保证账户快照和订单来自同一个SQLite一致性视图。
            db.execute("BEGIN")
            prior = db.execute(
                "SELECT payload_hash, order_id FROM paper_order_events WHERE event_id=?",
                (event_id,),
            ).fetchone()
            if prior is None:
                db.commit()
                return None
            if prior["payload_hash"] != digest or prior["order_id"] != order_id:
                raise ValueError("event_id已被不同账户/订单/成交内容使用")
            account = db.execute(
                "SELECT version, payload_json FROM paper_account_snapshots WHERE account_key=?",
                (key,),
            ).fetchone()
            row = db.execute(
                "SELECT * FROM paper_orders WHERE order_id=?", (order_id,)
            ).fetchone()
            if account is None or row is None:
                raise RuntimeError("成交幂等事件缺少账户快照或订单")
            try:
                account_state = _load_strict_json(account["payload_json"])
            except (TypeError, ValueError) as error:
                raise RuntimeError("成交幂等事件对应的账户快照损坏") from error
            if not isinstance(account_state, dict):
                raise RuntimeError("成交幂等事件对应的账户快照格式无效")
            db.commit()
        return {
            "account_version": account["version"],
            "account_state": account_state,
            "order": self._from_row(row),
            "idempotent_replay": True,
        }

    def apply_fill(
        self,
        order_id: str,
        *,
        event_id: str,
        fill_quantity: float,
        fill_price: float,
        expected_version: int,
        event_time: float | None = None,
        account_key: str | None = None,
        lease_owner_id: str | None = None,
    ) -> PaperOrder:
        """原子累计单笔增量成交，按成交量加权更新均价；支持撤单等待期间迟到成交。"""
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("event_id 不能为空")
        increment = _number(fill_quantity, "fill_quantity")
        price = _number(fill_price, "fill_price")
        if (
            isinstance(expected_version, bool)
            or not isinstance(expected_version, int)
            or expected_version < 0
        ):
            raise ValueError("订单版本号无效")
        timestamp = (
            time.time()
            if event_time is None
            else _number(event_time, "event_time", allow_zero=True)
        )
        payload = {
            "order_id": order_id,
            "fill_quantity": increment,
            "fill_price": price,
        }
        digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._assert_account_lease(db, account_key, lease_owner_id, timestamp)
                if account_key is not None:
                    self._assert_order_account(db, order_id, account_key)
                prior = db.execute(
                    "SELECT payload_hash FROM paper_order_events WHERE event_id=?",
                    (event_id,),
                ).fetchone()
                if prior is not None:
                    if prior["payload_hash"] != digest:
                        raise ValueError("event_id 已被不同成交内容使用")
                    row = db.execute(
                        "SELECT * FROM paper_orders WHERE order_id=?",
                        (order_id,),
                    ).fetchone()
                    if row is None:
                        raise KeyError(f"订单不存在：{order_id}")
                    db.commit()
                    return self._from_row(row)

                row = db.execute(
                    "SELECT * FROM paper_orders WHERE order_id=?",
                    (order_id,),
                ).fetchone()
                if row is None:
                    raise KeyError(f"订单不存在：{order_id}")
                old = self._from_row(row)
                if old.version != expected_version:
                    raise RuntimeError("订单版本冲突，拒绝应用成交")
                if old.status not in {"SUBMITTED", "PARTIALLY_FILLED", "CANCEL_PENDING"}:
                    raise ValueError("当前订单状态不允许新增成交")
                if timestamp < old.updated_at:
                    raise ValueError("成交事件时间不能早于订单更新时间")
                new_filled = old.filled_quantity + increment
                if new_filled > old.quantity and not math.isclose(
                    new_filled, old.quantity, rel_tol=1e-9, abs_tol=1e-12
                ):
                    raise ValueError("累计成交量不能超过订单数量")
                if math.isclose(
                    new_filled, old.quantity, rel_tol=1e-9, abs_tol=1e-12
                ):
                    new_filled = old.quantity
                    target = "FILLED"
                elif old.status == "CANCEL_PENDING":
                    target = "CANCEL_PENDING"
                else:
                    target = "PARTIALLY_FILLED"

                prior_notional = (
                    old.filled_quantity * old.average_fill_price
                    if old.filled_quantity > 0
                    else 0.0
                )
                average_price = (
                    prior_notional + increment * price
                ) / new_filled
                if not math.isfinite(average_price) or average_price <= 0:
                    raise ValueError("累计成交均价无效")

                updated_count = db.execute(
                    """UPDATE paper_orders SET status=?, filled_quantity=?,
                       average_fill_price=?, updated_at=?, version=version+1
                       WHERE order_id=? AND version=?""",
                    (
                        target, new_filled, average_price, timestamp,
                        order_id, expected_version,
                    ),
                ).rowcount
                if updated_count != 1:
                    raise RuntimeError("订单版本CAS冲突")
                db.execute(
                    """INSERT INTO paper_order_events
                       (event_id, order_id, payload_hash, from_status, to_status, created_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (event_id, order_id, digest, old.status, target, timestamp),
                )
                updated = db.execute(
                    "SELECT * FROM paper_orders WHERE order_id=?",
                    (order_id,),
                ).fetchone()
                db.commit()
                return self._from_row(updated)
            except Exception:
                db.rollback()
                raise

    def list_fill_evidence_for_account(
        self,
        account_key: str,
        symbol: str,
        *,
        start_timestamp: float | None = None,
        end_timestamp: float | None = None,
        after: dict[str, Any] | None = None,
        limit: int = 500,
    ) -> dict[str, Any]:
        """按账户/交易对读取不可变成交证据，使用(timestamp,event_id)稳定分页。

        时间戳沿用当前证据表的Unix秒字段；调用方不得将其误认为交易所毫秒时间。
        start/end均为包含边界，after为严格排他的复合游标。
        """
        key = self._account_key(account_key)
        if not isinstance(symbol, str) or not symbol or symbol != symbol.upper():
            raise ValueError("symbol必须是大写交易对")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit必须是1到1000之间的整数")
        start = None if start_timestamp is None else _number(
            start_timestamp, "start_timestamp", allow_zero=True
        )
        end = None if end_timestamp is None else _number(
            end_timestamp, "end_timestamp", allow_zero=True
        )
        if start is not None and end is not None and start > end:
            raise ValueError("start_timestamp不能晚于end_timestamp")

        cursor_timestamp = cursor_event_id = None
        if after is not None:
            if not isinstance(after, dict) or set(after) != {"fill_timestamp", "event_id"}:
                raise ValueError("after必须包含fill_timestamp和event_id")
            cursor_timestamp = _number(
                after["fill_timestamp"], "after.fill_timestamp", allow_zero=True
            )
            cursor_event_id = after["event_id"]
            if not isinstance(cursor_event_id, str) or not cursor_event_id.strip():
                raise ValueError("after.event_id无效")

        clauses = ["e.account_key=?", "o.symbol=?", "i.account_key=?"]
        params: list[Any] = [key, symbol, key]
        if start is not None:
            clauses.append("e.fill_timestamp>=?")
            params.append(start)
        if end is not None:
            clauses.append("e.fill_timestamp<=?")
            params.append(end)
        if cursor_timestamp is not None:
            clauses.append(
                "(e.fill_timestamp>? OR (e.fill_timestamp=? AND e.event_id>?))"
            )
            params.extend([cursor_timestamp, cursor_timestamp, cursor_event_id])

        query = (
            "SELECT e.event_id, e.order_id, e.account_key, o.symbol, o.side, "
            "i.intent_type, e.fill_quantity, e.fill_price, e.fee, "
            "e.fill_timestamp, e.fill_time_basis, "
            "e.decision_context_json, e.evidence_schema_version "
            "FROM paper_fill_evidence e "
            "JOIN paper_orders o ON o.order_id=e.order_id "
            "JOIN paper_order_intents i ON i.order_id=e.order_id "
            "WHERE " + " AND ".join(clauses) +
            " ORDER BY e.fill_timestamp, e.event_id LIMIT ?"
        )
        params.append(limit + 1)
        with self._connect() as db:
            rows = db.execute(query, tuple(params)).fetchall()

        has_more = len(rows) > limit
        page_rows = rows[:limit]
        items = []
        for row in page_rows:
            item = dict(row)
            try:
                context = _load_strict_json(item.pop("decision_context_json"))
            except (TypeError, ValueError) as error:
                raise RuntimeError(
                    f"成交证据决策上下文损坏，要求对账：{item['event_id']}"
                ) from error
            if not isinstance(context, dict):
                raise RuntimeError(
                    f"成交证据决策上下文格式无效，要求对账：{item['event_id']}"
                )
            item["decision_context"] = context
            items.append(item)

        last = page_rows[-1] if page_rows else None
        next_cursor = (
            {"fill_timestamp": last["fill_timestamp"], "event_id": last["event_id"]}
            if last is not None else None
        )
        return {
            "items": items,
            "next_cursor": next_cursor,
            "has_more": has_more,
        }

    def _mark_funding_reconciliation_required_in_transaction(
        self, db, account_key, *, symbol=None, cursor_timestamp_ms=None,
    ):
        """Pause the account ledger and all cursors without opening a nested transaction."""
        key = self._account_key(account_key)
        now = time.time()
        ledger = db.execute(
            "SELECT ledger_version FROM paper_funding_ledger_accounts WHERE account_key=?",
            (key,),
        ).fetchone()
        if ledger is None:
            prior_count = db.execute(
                "SELECT COUNT(*) FROM paper_funding_events WHERE account_key=?", (key,)
            ).fetchone()[0]
            if prior_count:
                raise RuntimeError("存在资金费事件但账户账本head缺失，无法安全标记对账")
            db.execute(
                "INSERT INTO paper_funding_ledger_accounts "
                "(account_key, ledger_version, cumulative_cashflow, status, updated_at) "
                "VALUES (?, 0, '0', 'reconciliation_required', ?)",
                (key, now),
            )
            ledger_version = 0
        else:
            ledger_version = ledger["ledger_version"]
            db.execute(
                "UPDATE paper_funding_ledger_accounts "
                "SET status='reconciliation_required', updated_at=? WHERE account_key=?",
                (now, key),
            )
        db.execute(
            "UPDATE paper_funding_cursors SET status='reconciliation_required', updated_at=? "
            "WHERE account_key=?",
            (now, key),
        )
        if symbol is not None or cursor_timestamp_ms is not None:
            if (
                not isinstance(symbol, str) or not symbol or symbol != symbol.upper()
                or isinstance(cursor_timestamp_ms, bool)
                or not isinstance(cursor_timestamp_ms, int)
                or cursor_timestamp_ms <= 0
            ):
                raise RuntimeError("资金费同秒对账游标身份无效")
            db.execute(
                """INSERT INTO paper_funding_cursors
                   (account_key, symbol, last_funding_timestamp_ms, status, updated_at)
                   VALUES (?, ?, ?, 'reconciliation_required', ?)
                   ON CONFLICT(account_key, symbol) DO UPDATE SET
                     last_funding_timestamp_ms=MAX(
                       paper_funding_cursors.last_funding_timestamp_ms,
                       excluded.last_funding_timestamp_ms
                     ),
                     status='reconciliation_required', updated_at=excluded.updated_at""",
                (key, symbol, cursor_timestamp_ms, now),
            )
        return {
            "account_key": key,
            "ledger_version": ledger_version,
            "status": "reconciliation_required",
        }

    def _has_funding_event_in_fill_second(self, db, account_key, fill_timestamp):
        if isinstance(fill_timestamp, bool) or not isinstance(fill_timestamp, (int, float)):
            raise RuntimeError("Paper成交时间无效，无法判定资金费同秒边界")
        if not math.isfinite(float(fill_timestamp)) or fill_timestamp < 0:
            raise RuntimeError("Paper成交时间无效，无法判定资金费同秒边界")
        second = int(fill_timestamp)
        row = db.execute(
            "SELECT event_id, symbol, funding_timestamp_ms FROM paper_funding_events "
            "WHERE account_key=? AND CAST(funding_timestamp_ms / 1000 AS INTEGER)=? "
            "LIMIT 1",
            (self._account_key(account_key), second),
        ).fetchone()
        return dict(row) if row is not None else None

    def _attach_open_funding_anchor_in_transaction(
        self, db, *, account_key, symbol, order_id, event_id,
        previous_state, current_state,
    ):
        """Attach a verified funding-ledger prefix to a newly filled OPEN position."""
        key = self._account_key(account_key)
        previous_position = (
            previous_state.get("position")
            if isinstance(previous_state, dict) else None
        )
        position = current_state.get("position") if isinstance(current_state, dict) else None
        if previous_position is not None or not isinstance(position, dict):
            raise RuntimeError("OPEN成交前后持仓快照不连续，拒绝写入资金费锚点")
        if "position_id" not in position and "entry_order_id" not in position:
            # Generic order-state clients may store a lightweight position payload,
            # but such a payload cannot prove a PaperTrader funding history anchor.
            self._mark_funding_reconciliation_required_in_transaction(db, key)
            current_state["funding_reconciliation_required"] = True
            return None
        if (
            position.get("entry_order_id") != order_id
            or position.get("symbol") != symbol
            or not isinstance(position.get("position_id"), str)
            or not position["position_id"].strip()
        ):
            raise RuntimeError("OPEN成交与新持仓身份不匹配，拒绝写入资金费锚点")
        row = db.execute(
            """SELECT e.event_id, e.order_id, e.account_key, e.fill_quantity,
                      e.fill_price, e.fill_timestamp, e.fill_time_basis,
                      o.symbol, o.quantity AS order_quantity, o.status AS order_status,
                      i.intent_type, i.payload_json AS intent_json,
                      ev.to_status, ev.created_at AS event_timestamp
               FROM paper_fill_evidence e
               JOIN paper_orders o ON o.order_id=e.order_id
               JOIN paper_order_intents i ON i.order_id=o.order_id
               JOIN paper_order_events ev
                 ON ev.event_id=e.event_id AND ev.order_id=o.order_id
               WHERE e.event_id=? AND e.order_id=? AND e.account_key=?
                 AND o.symbol=? AND i.account_key=?""",
            (event_id, order_id, key, symbol, key),
        ).fetchone()
        if row is None:
            raise RuntimeError("OPEN成交缺少可信数据库证据，拒绝写入资金费锚点")
        if (
            row["intent_type"] != "OPEN"
            or row["order_status"] != "FILLED"
            or row["to_status"] != "FILLED"
            or row["fill_time_basis"] != "paper_engine_event_time_seconds"
            or not math.isclose(
                row["fill_timestamp"], row["event_timestamp"],
                rel_tol=0, abs_tol=1e-9,
            )
            or not math.isclose(
                row["fill_quantity"], row["order_quantity"],
                rel_tol=1e-9, abs_tol=1e-12,
            )
            or not math.isclose(
                row["fill_quantity"], position.get("quantity", -1),
                rel_tol=1e-9, abs_tol=1e-12,
            )
            or not math.isclose(
                row["fill_price"], position.get("entry_price", -1),
                rel_tol=1e-9, abs_tol=1e-12,
            )
        ):
            raise RuntimeError("OPEN成交证据状态或时间基准无效，拒绝写入资金费锚点")
        try:
            intent = _load_strict_json(row["intent_json"])
        except (TypeError, ValueError) as error:
            raise RuntimeError("OPEN成交intent损坏，拒绝写入资金费锚点") from error
        if (
            not isinstance(intent, dict)
            or intent.get("intent_type") != "OPEN"
            or intent.get("symbol") != symbol
            or intent.get("side") != position.get("side")
        ):
            raise RuntimeError("OPEN成交intent与持仓不匹配，拒绝写入资金费锚点")
        collision = self._has_funding_event_in_fill_second(
            db, key, row["fill_timestamp"]
        )
        if collision is not None:
            self._mark_funding_reconciliation_required_in_transaction(
                db, key, symbol=collision["symbol"],
                cursor_timestamp_ms=collision["funding_timestamp_ms"],
            )
            current_state["funding_reconciliation_required"] = True
            return None
        head = self._verify_funding_ledger_head_in_transaction(db, key)
        cursor_count = db.execute(
            "SELECT COUNT(*) FROM paper_funding_cursors WHERE account_key=?", (key,)
        ).fetchone()[0]
        if head["ledger_version"] == 0 and cursor_count:
            self._mark_funding_reconciliation_required_in_transaction(db, key)
            current_state["funding_reconciliation_required"] = True
            return None
        position["funding_ledger_version_at_open"] = head["ledger_version"]
        position["cumulative_funding_cashflow_at_open"] = head["cumulative_cashflow"]
        return head

    def _attach_final_close_funding_anchor_in_transaction(
        self, db, *, account_key, order_id, event_id,
        previous_state, current_state, close_evidence,
    ):
        """Attach a close prefix only to the unique history row for this position."""
        key = self._account_key(account_key)
        position = previous_state.get("position") if isinstance(previous_state, dict) else None
        if not isinstance(position, dict):
            raise RuntimeError("最终平仓资金费锚点缺少原持仓快照")
        open_version = position.get("funding_ledger_version_at_open")
        open_cashflow = position.get("cumulative_funding_cashflow_at_open")
        if open_version is None and open_cashflow is None:
            # An empty local ledger does not prove that historical funding data is complete.
            self._mark_funding_reconciliation_required_in_transaction(db, key)
            current_state["funding_reconciliation_required"] = True
            return False
        if (
            isinstance(open_version, bool)
            or not isinstance(open_version, int)
            or open_version < 0
            or not isinstance(open_cashflow, str)
            or not open_cashflow.strip()
        ):
            raise RuntimeError("原持仓资金费开仓锚点不完整，要求对账")
        from decimal import Decimal, InvalidOperation
        try:
            opening_amount = Decimal(open_cashflow)
        except (InvalidOperation, TypeError, ValueError):
            raise RuntimeError("原持仓资金费开仓金额无效，要求对账") from None
        if not opening_amount.is_finite():
            raise RuntimeError("原持仓资金费开仓金额非有限值，要求对账")

        collision = self._has_funding_event_in_fill_second(
            db, key, close_evidence.get("fill_timestamp")
        )
        if collision is not None:
            self._mark_funding_reconciliation_required_in_transaction(
                db, key, symbol=collision["symbol"],
                cursor_timestamp_ms=collision["funding_timestamp_ms"],
            )
            current_state["funding_reconciliation_required"] = True
            return False
        ledger_row = db.execute(
            "SELECT status FROM paper_funding_ledger_accounts WHERE account_key=?", (key,)
        ).fetchone()
        if ledger_row is not None and ledger_row["status"] != "healthy":
            current_state["funding_reconciliation_required"] = True
            return False
        head = self._verify_funding_ledger_head_in_transaction(db, key)
        history = current_state.get("history") if isinstance(current_state, dict) else None
        if not isinstance(history, list):
            raise RuntimeError("最终平仓账户历史格式无效，拒绝写入资金费锚点")
        matches = [
            item for item in history
            if isinstance(item, dict)
            and item.get("position_id") == position.get("position_id")
            and item.get("entry_order_id") == position.get("entry_order_id")
            and item.get("close_order_id") == order_id
            and item.get("symbol") == position.get("symbol")
        ]
        if len(matches) != 1:
            raise RuntimeError("最终平仓历史记录无法唯一匹配持仓/订单身份，拒绝写入资金费锚点")
        trade = matches[0]
        if (
            trade.get("funding_ledger_version_at_open") != open_version
            or trade.get("cumulative_funding_cashflow_at_open") != open_cashflow
        ):
            raise RuntimeError("最终平仓历史记录的开仓资金费锚点与原持仓不一致，要求对账")
        if (
            not isinstance(close_evidence, dict)
            or close_evidence.get("event_id") != event_id
            or close_evidence.get("order_id") != order_id
            or close_evidence.get("fill_time_basis") != "paper_engine_event_time_seconds"
        ):
            raise RuntimeError("最终平仓成交证据与资金费锚点身份不匹配")
        trade["funding_ledger_version_at_close"] = head["ledger_version"]
        trade["cumulative_funding_cashflow_at_close"] = head["cumulative_cashflow"]
        trade["close_fill_event_id"] = event_id
        trade["close_fill_time_basis"] = close_evidence["fill_time_basis"]
        return True

    def _verify_final_close_fill_evidence_in_transaction(
        self, db, *, account_key, symbol, order_id, event_id,
        previous_state, current_state,
    ):
        """Verify a final CLOSE fill using rows visible in the active SQLite transaction."""
        key = self._account_key(account_key)
        previous_position = previous_state.get("position") if isinstance(previous_state, dict) else None
        current_position = current_state.get("position") if isinstance(current_state, dict) else None
        if not isinstance(previous_position, dict) or current_position is not None:
            raise RuntimeError("最终平仓前后账户持仓快照不连续，要求对账")
        row = db.execute(
            """SELECT e.event_id, e.order_id, e.account_key, o.symbol, o.side,
                      o.quantity AS order_quantity, o.filled_quantity,
                      o.average_fill_price, o.status AS order_status,
                      i.intent_type, i.payload_json AS intent_json,
                      e.fill_quantity, e.fill_price, e.fee, e.fill_timestamp,
                      e.fill_time_basis, ev.to_status, ev.created_at AS event_timestamp
               FROM paper_fill_evidence e
               JOIN paper_orders o ON o.order_id=e.order_id
               JOIN paper_order_intents i ON i.order_id=o.order_id
               JOIN paper_order_events ev
                 ON ev.event_id=e.event_id AND ev.order_id=o.order_id
               WHERE e.event_id=? AND e.order_id=? AND e.account_key=?
                 AND o.symbol=? AND i.account_key=?""",
            (event_id, order_id, key, symbol, key),
        ).fetchone()
        if row is None:
            raise RuntimeError("最终平仓成交证据不存在或账户/交易对/订单归属不匹配，要求对账")
        item = dict(row)
        if (
            item["intent_type"] != "CLOSE"
            or item["order_status"] != "FILLED"
            or item["to_status"] != "FILLED"
            or not math.isclose(item["filled_quantity"], item["order_quantity"], rel_tol=1e-9, abs_tol=1e-12)
            or not math.isfinite(item["fill_quantity"])
            or item["fill_quantity"] <= 0
            or item["fill_quantity"] > item["order_quantity"] + 1e-12
            or item["fill_time_basis"] != "paper_engine_event_time_seconds"
            or not math.isclose(item["fill_timestamp"], item["event_timestamp"], rel_tol=0, abs_tol=1e-9)
        ):
            raise RuntimeError("成交证据不是可信的最终完整平仓成交，要求对账")
        try:
            intent = _load_strict_json(item.pop("intent_json"))
        except (TypeError, ValueError) as error:
            raise RuntimeError("最终平仓intent损坏，要求对账") from error
        identity = intent.get("position_identity") if isinstance(intent, dict) else None
        try:
            previous_quantity = float(previous_position.get("quantity", -1))
        except (TypeError, ValueError):
            previous_quantity = -1
        if (
            not isinstance(intent, dict)
            or intent.get("intent_type") != "CLOSE"
            or intent.get("symbol") != symbol
            or not isinstance(identity, str)
            or not identity.strip()
            or previous_position.get("position_id") != identity
            or previous_position.get("symbol") != symbol
            or previous_position.get("close_order_id") != order_id
            or not math.isclose(
                previous_quantity,
                item["order_quantity"] - (item["filled_quantity"] - item["fill_quantity"]),
                rel_tol=1e-9, abs_tol=1e-12,
            )
        ):
            raise RuntimeError("最终平仓成交与原持仓身份/数量不匹配，要求对账")
        item["intent"] = intent
        item["fill_time_basis"] = "paper_engine_event_time_seconds"
        return item

    def get_verified_final_close_fill_evidence(
        self, account_key: str, symbol: str, order_id: str, event_id: str
    ) -> dict[str, Any]:
        """Return only a database-backed final CLOSE fill for this account/order.

        The fill must be the event that moved the order to FILLED, the order
        must be fully filled, and its immutable evidence must use the explicit
        Paper-engine seconds time basis. This is a verification primitive; it
        does not itself attach a funding-ledger anchor to trade history.
        """
        key = self._account_key(account_key)
        for name, value in (("symbol", symbol), ("order_id", order_id), ("event_id", event_id)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name}无效")
        if symbol != symbol.upper():
            raise ValueError("symbol必须是大写交易对")
        with self._connect() as db:
            row = db.execute(
                """SELECT e.event_id, e.order_id, e.account_key, o.symbol, o.side,
                          o.quantity AS order_quantity, o.filled_quantity,
                          o.average_fill_price, o.status AS order_status,
                          i.intent_type, i.payload_json AS intent_json,
                          e.fill_quantity, e.fill_price, e.fee, e.fill_timestamp,
                          e.fill_time_basis, ev.to_status
                   FROM paper_fill_evidence e
                   JOIN paper_orders o ON o.order_id=e.order_id
                   JOIN paper_order_intents i ON i.order_id=o.order_id
                   JOIN paper_order_events ev
                     ON ev.event_id=e.event_id AND ev.order_id=o.order_id
                   WHERE e.event_id=? AND e.order_id=? AND e.account_key=?
                     AND o.symbol=? AND i.account_key=?""",
                (event_id, order_id, key, symbol, key),
            ).fetchone()
            snapshot = db.execute(
                "SELECT payload_json FROM paper_account_snapshots WHERE account_key=?",
                (key,),
            ).fetchone()
        if row is None:
            raise RuntimeError("最终平仓成交证据不存在或账户/交易对/订单归属不匹配，要求对账")
        item = dict(row)
        if (
            item["intent_type"] != "CLOSE"
            or item["order_status"] != "FILLED"
            or item["to_status"] != "FILLED"
            or not math.isclose(
                item["filled_quantity"], item["order_quantity"],
                rel_tol=1e-9, abs_tol=1e-12,
            )
            or item["fill_time_basis"] != "paper_engine_event_time_seconds"
        ):
            raise RuntimeError("成交证据不是可信的最终完整平仓成交，要求对账")
        try:
            intent = _load_strict_json(item.pop("intent_json"))
        except (TypeError, ValueError) as error:
            raise RuntimeError("最终平仓intent损坏，要求对账") from error
        if not isinstance(intent, dict) or intent.get("intent_type") != "CLOSE":
            raise RuntimeError("最终平仓intent格式无效，要求对账")
        if snapshot is None:
            raise RuntimeError("最终平仓成交缺少当前账户快照，要求对账")
        try:
            current_state = _load_strict_json(snapshot["payload_json"])
        except (TypeError, ValueError) as error:
            raise RuntimeError("最终平仓账户快照损坏，要求对账") from error
        if not isinstance(current_state, dict):
            raise RuntimeError("最终平仓账户快照格式无效，要求对账")
        current_position = current_state.get("position")
        if (
            isinstance(current_position, dict)
            and current_position.get("position_id") == intent.get("position_identity")
        ):
            raise RuntimeError("平仓订单已成交但对应持仓仍存在，不是最终平仓，要求对账")
        item["intent"] = intent
        item["fill_time_basis"] = "paper_engine_event_time_seconds"
        return item

    def list_events(self, order_id: str) -> list[dict]:
        with self._connect() as db:
            rows = db.execute(
                """SELECT event_id, order_id, from_status, to_status, created_at
                   FROM paper_order_events WHERE order_id = ?
                   ORDER BY rowid""", (order_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    def list_events_for_account(self, account_key: str, order_id: str) -> list[dict]:
        """仅返回订单intent归属当前账户的事件；外账户和legacy孤儿订单不可见。"""
        key = self._account_key(account_key)
        if not isinstance(order_id, str) or not order_id.strip():
            raise ValueError("order_id无效")
        with self._connect() as db:
            rows = db.execute(
                """SELECT e.event_id, e.order_id, e.from_status, e.to_status, e.created_at
                   FROM paper_order_events e
                   JOIN paper_order_intents i ON i.order_id=e.order_id
                   WHERE e.order_id=? AND i.account_key=?
                   ORDER BY e.rowid""",
                (order_id.strip(), key),
            ).fetchall()
        return [dict(row) for row in rows]

    def apply_event(self, order_id: str, *, event_id: str, status: str,
                    filled_quantity: float | None = None,
                    average_fill_price: float | None = None,
                    rejection_reason: str | None = None,
                    expected_version: int | None = None,
                    event_time: float | None = None,
                    account_key: str | None = None,
                    lease_owner_id: str | None = None) -> PaperOrder:
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("event_id 不能为空")
        target = status.value if isinstance(status, PaperOrderStatus) else status
        if target not in _ALLOWED_TRANSITIONS:
            raise ValueError("未知订单状态")
        timestamp = time.time() if event_time is None else _number(event_time, "event_time", allow_zero=True)
        if rejection_reason is not None and not isinstance(rejection_reason, str):
            raise ValueError("rejection_reason 必须是字符串")

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._assert_account_lease(db, account_key, lease_owner_id, timestamp)
                if account_key is not None:
                    self._assert_order_account(db, order_id, account_key)
                row = db.execute("SELECT * FROM paper_orders WHERE order_id = ?", (order_id,)).fetchone()
                if row is None:
                    raise KeyError(f"订单不存在：{order_id}")
                old = self._from_row(row)
                requested_fill = old.filled_quantity if filled_quantity is None else _number(
                    filled_quantity, "filled_quantity", allow_zero=True
                )
                requested_avg = old.average_fill_price if average_fill_price is None else _number(
                    average_fill_price, "average_fill_price"
                )
                payload = {
                    "order_id": order_id, "status": target,
                    "filled_quantity": requested_fill, "average_fill_price": requested_avg,
                    "rejection_reason": rejection_reason, "expected_version": expected_version,
                }
                digest = hashlib.sha256(
                    json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest()
                prior_event = db.execute(
                    "SELECT payload_hash FROM paper_order_events WHERE event_id = ?", (event_id,)
                ).fetchone()
                if prior_event:
                    if prior_event["payload_hash"] != digest:
                        raise ValueError("event_id 已被不同内容使用")
                    db.commit()
                    return old

                if expected_version is not None and (
                    isinstance(expected_version, bool) or not isinstance(expected_version, int)
                    or expected_version != old.version
                ):
                    raise RuntimeError("订单版本冲突，拒绝使用过期状态更新")
                if old.is_terminal:
                    raise ValueError("订单已处于终态，拒绝后续状态变更")
                if target not in _ALLOWED_TRANSITIONS[old.status]:
                    raise ValueError(f"非法订单状态转换：{old.status} -> {target}")
                if requested_fill < old.filled_quantity:
                    raise ValueError("累计成交量不能倒退")
                if requested_fill > old.quantity:
                    raise ValueError("累计成交量不能超过订单数量")
                if requested_fill > 0 and requested_avg is None:
                    raise ValueError("已有成交量时必须提供有效成交均价")
                if requested_fill == 0 and requested_avg is not None:
                    raise ValueError("零成交量订单不能设置成交均价")
                if target == "PARTIALLY_FILLED" and not (0 < requested_fill < old.quantity):
                    raise ValueError("部分成交状态必须满足 0 < 成交量 < 订单量")
                if target == "FILLED" and not math.isclose(
                    requested_fill, old.quantity, rel_tol=1e-9, abs_tol=1e-12
                ):
                    raise ValueError("FILLED 状态要求累计成交量等于订单数量")
                if target in {"SUBMITTED", "CANCEL_PENDING"} and requested_fill != old.filled_quantity:
                    raise ValueError("该状态转换不能改变累计成交量")
                if target == "REJECTED" and requested_fill > 0:
                    raise ValueError("存在成交的订单不能标记为 REJECTED")
                if target == "REJECTED" and not rejection_reason:
                    raise ValueError("REJECTED 必须记录原因")
                if target != "REJECTED" and rejection_reason is not None:
                    raise ValueError("仅 REJECTED 状态允许填写拒绝原因")
                if timestamp < old.updated_at:
                    raise ValueError("订单事件时间不能早于上一次状态更新时间")

                updated_count = db.execute(
                    """UPDATE paper_orders SET status = ?, filled_quantity = ?,
                       average_fill_price = ?, updated_at = ?, version = version + 1,
                       rejection_reason = ? WHERE order_id = ? AND version = ?""",
                    (target, requested_fill, requested_avg, timestamp,
                     rejection_reason, order_id, old.version),
                ).rowcount
                if updated_count != 1:
                    raise RuntimeError("订单版本 CAS 冲突")
                db.execute(
                    """INSERT INTO paper_order_events
                       (event_id, order_id, payload_hash, from_status, to_status, created_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (event_id, order_id, digest, old.status, target, timestamp),
                )
                updated = db.execute("SELECT * FROM paper_orders WHERE order_id = ?", (order_id,)).fetchone()
                db.commit()
                return self._from_row(updated)
            except Exception:
                db.rollback()
                raise

    def expire_order(self, order_id: str, *, event_id: str, now: float | None = None,
                     timeout_seconds: float = 30.0,
                     account_key: str | None = None,
                     lease_owner_id: str | None = None) -> PaperOrder:
        timeout = _number(timeout_seconds, "timeout_seconds")
        current_time = time.time() if now is None else _number(now, "now", allow_zero=True)
        order = self.get_order(order_id)
        if order is None:
            raise KeyError(f"订单不存在：{order_id}")
        if order.is_terminal:
            return order
        if current_time - order.created_at < timeout:
            raise ValueError("订单尚未达到超时期限")
        return self.apply_event(
            order_id, event_id=event_id, status="EXPIRED",
            filled_quantity=order.filled_quantity,
            average_fill_price=order.average_fill_price,
            event_time=max(current_time, order.updated_at),
            expected_version=order.version,
            account_key=account_key,
            lease_owner_id=lease_owner_id,
        )

    def get_recovery_status(self, order_id: str) -> dict:
        order = self.get_order(order_id)
        if order is None:
            raise KeyError(f"订单不存在：{order_id}")

        # A NEW row is not sufficient evidence for a safe submit: the immutable,
        # checksummed account intent must exist and match the order itself.
        intent = None
        intent_error = None
        with self._connect() as db:
            row = db.execute(
                "SELECT account_key FROM paper_order_intents WHERE order_id=?",
                (order_id,),
            ).fetchone()
        if row is None:
            intent_error = "订单缺少账户交易intent，禁止自动提交"
        else:
            try:
                intent = self.get_order_intent(row["account_key"], order_id)
                if intent is None:
                    raise ValueError("订单intent不存在")
                payload = intent["payload"]
                expected_side = (
                    ("BUY" if payload["side"] == "long" else "SELL")
                    if payload["intent_type"] == "OPEN"
                    else ("SELL" if payload["side"] == "long" else "BUY")
                )
                if (
                    payload["symbol"] != order.symbol
                    or not math.isclose(
                        float(payload["quantity"]), order.quantity,
                        rel_tol=1e-9, abs_tol=1e-12,
                    )
                    or expected_side != order.side
                ):
                    raise ValueError("订单与持久化intent不一致")
            except (TypeError, KeyError, ValueError) as error:
                intent_error = str(error) or "订单intent校验失败"
                intent = None

        if intent is None:
            action = "manual_review"
        elif order.status == "NEW":
            action = "safe_to_submit"
        elif order.status in {"SUBMITTED", "PARTIALLY_FILLED", "CANCEL_PENDING"}:
            action = "reconcile_before_action"
        else:
            action = "terminal_no_replay"
        return {
            "mode": "paper_only", "order_id": order.order_id,
            "status": order.status, "version": order.version,
            "filled_quantity": order.filled_quantity,
            "remaining_quantity": order.remaining_quantity,
            "is_terminal": order.is_terminal,
            "intent_valid": intent is not None,
            "recovery_error": intent_error,
            "recovery_action": action,
            "automatic_resubmit_allowed": intent is not None and order.status == "NEW",
        }
