"""策略参数版本、实验登记与人工晋级治理。

候选参数不可变；激活/回滚必须由具名人员显式批准并进行版本CAS。
本模块不自动选择策略，也不允许AI直接修改风控边界。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from threading import RLock


_STRATEGY_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MAX_JSON_BYTES = 65_536

_APPROVER_ID = re.compile(r"^[A-Za-z0-9_.@-]{1,64}$")
_SIGNATURE = re.compile(r"^[0-9a-f]{64}$")


def _reject_duplicate_approver_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("策略审批密钥映射不能包含重复审批人ID")
        result[key] = value
    return result


def _normalize_approver_keys(value):
    if value is None:
        value = os.getenv("PAPER_STRATEGY_APPROVER_KEYS")
    if value is None or (isinstance(value, str) and not value.strip()):
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value, object_pairs_hook=_reject_duplicate_approver_pairs)
        except json.JSONDecodeError:
            raise ValueError("PAPER_STRATEGY_APPROVER_KEYS必须是JSON对象") from None
    if value == {}:
        return {}
    if not isinstance(value, dict) or not 1 <= len(value) <= 100:
        raise ValueError("策略审批密钥映射必须包含1到100个审批人")
    normalized = {}
    secrets_seen = set()
    for actor, secret in value.items():
        if not isinstance(actor, str) or not _APPROVER_ID.fullmatch(actor):
            raise ValueError("策略审批人ID格式无效")
        if not isinstance(secret, str) or len(secret) < 32:
            raise ValueError("每个策略审批密钥必须至少32字符")
        if secret in secrets_seen:
            raise ValueError("不同策略审批人必须使用不同密钥")
        normalized[actor] = secret
        secrets_seen.add(secret)
    return normalized


def _approval_payload(action, strategy_id, version, expected_active_version, actor, reason):
    return {
        "action": action,
        "strategy_id": strategy_id,
        "version": version,
        "expected_active_version": expected_active_version,
        "approved_by": actor,
        "reason": reason,
    }



_PROTECTED_RISK_KEYS = {
    "risk", "riskconfig", "risklimits", "riskbudget",
    "maxriskpertrade", "maxriskpercent", "maxpositionratio",
    "maxpositionpercent", "maxleverage", "leverage",
    "positionsize", "positionratio", "allowshort", "shortenabled",
    "shortapproval", "shortapproved", "initialbalance", "accountbalance",
    "stoploss", "stoplossdistance", "stoplosspct", "maxdrawdown",
    "maxdailyloss", "dailylosslimit", "maxconsecutivelosses",
    "consecutivelosslimit", "maxpositions", "maxpositioncount",
    "maxgrossexposure", "maxaltcoinriskpercent",
    "maxaltcoinpositionpercent", "maxportfolioexposure",
    "maxsinglepositionexposure", "maxcorrelatedexposure",
    "correlationthreshold",
}


def _validate_strategy_config_policy(value, path="config"):
    """Prevent strategy candidates from carrying account/risk-limit overrides."""
    if isinstance(value, dict):
        for key, item in value.items():
            normalized = re.sub(r"[^a-z0-9]", "", key.lower()) if isinstance(key, str) else ""
            if normalized in _PROTECTED_RISK_KEYS:
                raise ValueError(
                    f"{path}.{key}属于受保护的账户/风险配置，策略候选不得修改"
                )
            _validate_strategy_config_policy(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _validate_strategy_config_policy(item, f"{path}[{index}]")



def _validate_json_value(value, path="config"):
    if value is None or isinstance(value, (str, bool)):
        return
    if isinstance(value, int):
        if value.bit_length() > 256:
            raise ValueError(f"{path}整数过大")
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{path}包含非有限数字")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _validate_json_value(item, f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{path}对象键必须是字符串")
            _validate_json_value(item, f"{path}.{key}")
        return
    raise ValueError(f"{path}包含不支持的数据类型：{type(value).__name__}")


def _canonical_json(value, label):
    if not isinstance(value, dict):
        raise ValueError(f"{label}必须是对象")
    _validate_json_value(value, label)
    try:
        encoded = json.dumps(
            value, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"{label}无法序列化：{error}") from None
    if len(encoded.encode("utf-8")) > _MAX_JSON_BYTES:
        raise ValueError(f"{label}超过64KiB限制")
    return encoded


def _required_text(value, label, maximum=256):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum:
        raise ValueError(f"{label}必须是1到{maximum}个字符的非空字符串")
    return value.strip()


class StrategyRegistry:
    """SQLite策略注册表；SQLite单机文件，不提供跨主机分布式一致性。"""

    def __init__(self, database_path="data/strategy_registry.sqlite3", *, approver_keys=None):
        self.approver_keys = _normalize_approver_keys(approver_keys)
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("database_path不能为空")
        if str(database_path) == ":memory:":
            raise ValueError("策略注册表需要持久化SQLite文件路径")
        self.database_path = str(Path(database_path).expanduser())
        Path(self.database_path).parent.mkdir(
            parents=True, exist_ok=True,
        )
        self._lock = RLock()
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS strategy_versions (
                    strategy_id TEXT NOT NULL,
                    version INTEGER NOT NULL CHECK(version > 0),
                    config_json TEXT NOT NULL,
                    config_sha256 TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    created_by TEXT NOT NULL,
                    notes TEXT NOT NULL,
                    PRIMARY KEY(strategy_id, version)
                );
                CREATE TABLE IF NOT EXISTS strategy_heads (
                    strategy_id TEXT PRIMARY KEY,
                    active_version INTEGER NOT NULL,
                    updated_at REAL NOT NULL,
                    FOREIGN KEY(strategy_id, active_version)
                        REFERENCES strategy_versions(strategy_id, version)
                );
                CREATE TABLE IF NOT EXISTS strategy_audit_events (
                    event_id TEXT PRIMARY KEY,
                    strategy_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    previous_version INTEGER,
                    actor TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS strategy_experiments (
                    experiment_id TEXT PRIMARY KEY,
                    strategy_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    dataset_sha256 TEXT NOT NULL,
                    metrics_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    created_by TEXT NOT NULL,
                    notes TEXT NOT NULL,
                    FOREIGN KEY(strategy_id, version)
                        REFERENCES strategy_versions(strategy_id, version)
                );
                CREATE INDEX IF NOT EXISTS idx_strategy_experiments_version
                    ON strategy_experiments(strategy_id, version, created_at);
                CREATE INDEX IF NOT EXISTS idx_strategy_audit_strategy
                    ON strategy_audit_events(strategy_id, created_at);
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(
            self.database_path, timeout=5.0, isolation_level=None,
        )
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=5000")
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def _validate_strategy_id(strategy_id):
        if not isinstance(strategy_id, str) or not _STRATEGY_ID.fullmatch(strategy_id):
            raise ValueError("strategy_id必须是小写字母、数字、下划线或连字符")
        return strategy_id

    def register_candidate(self, strategy_id, config, *, created_by, notes=""):
        strategy_id = self._validate_strategy_id(strategy_id)
        actor = _required_text(created_by, "created_by")
        if not isinstance(notes, str) or len(notes) > 2000:
            raise ValueError("notes必须是字符串且不超过2000字符")
        _validate_strategy_config_policy(config)
        config_json = _canonical_json(config, "config")
        digest = hashlib.sha256(config_json.encode("utf-8")).hexdigest()
        now = time.time()
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT COALESCE(MAX(version), 0) AS version "
                "FROM strategy_versions WHERE strategy_id=?",
                (strategy_id,),
            ).fetchone()
            version = int(row["version"]) + 1
            db.execute(
                """INSERT INTO strategy_versions
                   (strategy_id, version, config_json, config_sha256,
                    created_at, created_by, notes)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (strategy_id, version, config_json, digest, now, actor, notes),
            )
            self._append_audit(
                db, strategy_id, "candidate_created", version, None,
                actor, notes or "candidate created", now,
                {"config_sha256": digest},
            )
            db.commit()
        return {
            "strategy_id": strategy_id,
            "version": version,
            "config_sha256": digest,
            "status": "candidate",
        }

    def _append_audit(
        self, db, strategy_id, action, version, previous_version,
        actor, reason, now, payload,
    ):
        db.execute(
            """INSERT INTO strategy_audit_events
               (event_id, strategy_id, action, version, previous_version,
                actor, reason, created_at, payload_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                uuid.uuid4().hex, strategy_id, action, version,
                previous_version, actor, reason, now,
                _canonical_json(payload, "audit_payload"),
            ),
        )


    def create_approval_signature(
        self, action, strategy_id, version, *, approved_by,
        expected_active_version, reason, approval_signature=None,
    ):
        """Create an HMAC approval bound to one exact promotion/rollback request."""
        actor = _required_text(approved_by, "approved_by", maximum=64)
        secret = self.approver_keys.get(actor)
        if secret is None:
            raise ValueError("未配置该审批人的独立密钥")
        if action not in {"promote", "rollback"}:
            raise ValueError("审批action无效")
        strategy_id = self._validate_strategy_id(strategy_id)
        if isinstance(version, bool) or not isinstance(version, int) or version <= 0:
            raise ValueError("version必须是正整数")
        if expected_active_version is not None and (
            isinstance(expected_active_version, bool)
            or not isinstance(expected_active_version, int)
            or expected_active_version <= 0
        ):
            raise ValueError("expected_active_version必须是正整数或None")
        reason = _required_text(reason, "reason", maximum=2000)
        payload = _approval_payload(
            action, strategy_id, version, expected_active_version, actor, reason,
        )
        encoded = _canonical_json(payload, "approval")
        return hmac.new(secret.encode("utf-8"), encoded.encode("utf-8"), hashlib.sha256).hexdigest()

    def _verify_approval_signature(
        self, action, strategy_id, version, *, approved_by,
        expected_active_version, reason, signature,
    ):
        secret = self.approver_keys.get(approved_by)
        if secret is None or not isinstance(signature, str) or not _SIGNATURE.fullmatch(signature):
            raise ValueError("策略晋级/回滚必须提供已认证审批人的有效签名")
        payload = _approval_payload(
            action, strategy_id, version, expected_active_version, approved_by, reason,
        )
        encoded = _canonical_json(payload, "approval")
        expected = hmac.new(
            secret.encode("utf-8"), encoded.encode("utf-8"), hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError("策略审批签名无效或与本次操作内容不匹配")

    def _set_active(
        self, strategy_id, version, *, approved_by,
        expected_active_version, reason, action, approval_signature=None,
    ):
        strategy_id = self._validate_strategy_id(strategy_id)
        actor = _required_text(approved_by, "approved_by")
        reason = _required_text(reason, "reason", maximum=2000)
        if isinstance(version, bool) or not isinstance(version, int) or version <= 0:
            raise ValueError("version必须是正整数")
        if expected_active_version is not None and (
            isinstance(expected_active_version, bool)
            or not isinstance(expected_active_version, int)
            or expected_active_version <= 0
        ):
            raise ValueError("expected_active_version必须是正整数或None")
        now = time.time()
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            candidate = db.execute(
                "SELECT version FROM strategy_versions WHERE strategy_id=? AND version=?",
                (strategy_id, version),
            ).fetchone()
            if candidate is None:
                raise ValueError("目标策略版本不存在")
            head = db.execute(
                "SELECT active_version FROM strategy_heads WHERE strategy_id=?",
                (strategy_id,),
            ).fetchone()
            current = None if head is None else int(head["active_version"])
            if current != expected_active_version:
                raise RuntimeError("策略激活版本冲突，请刷新当前版本后重试")
            self._verify_approval_signature(
                action, strategy_id, version,
                approved_by=actor,
                expected_active_version=expected_active_version,
                reason=reason,
                signature=approval_signature,
            )
            if action == "rollback" and (
                current is None or version >= current
            ):
                raise ValueError("回滚目标必须是当前激活版本之前的历史版本")
            db.execute(
                """INSERT INTO strategy_heads(strategy_id, active_version, updated_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(strategy_id) DO UPDATE SET
                       active_version=excluded.active_version,
                       updated_at=excluded.updated_at""",
                (strategy_id, version, now),
            )
            self._append_audit(
                db, strategy_id, action, version, current,
                actor, reason, now,
                {"expected_active_version": expected_active_version},
            )
            db.commit()
        return {
            "strategy_id": strategy_id,
            "active_version": version,
            "previous_version": current,
            "action": action,
        }

    def promote(
        self, strategy_id, version, *, approved_by,
        expected_active_version=None, reason, approval_signature=None,
    ):
        return self._set_active(
            strategy_id, version, approved_by=approved_by,
            expected_active_version=expected_active_version,
            reason=reason, action="promote", approval_signature=approval_signature,
        )

    def rollback(
        self, strategy_id, version, *, approved_by,
        expected_active_version, reason, approval_signature=None,
    ):
        return self._set_active(
            strategy_id, version, approved_by=approved_by,
            expected_active_version=expected_active_version,
            reason=reason, action="rollback", approval_signature=approval_signature,
        )

    @staticmethod
    def _validate_version(version):
        if isinstance(version, bool) or not isinstance(version, int) or version <= 0:
            raise ValueError("version必须是正整数")
        return version

    def get_version(self, strategy_id, version):
        strategy_id = self._validate_strategy_id(strategy_id)
        version = self._validate_version(version)
        with self._connect() as db:
            row = db.execute(
                """SELECT strategy_id, version, config_json, config_sha256,
                          created_at, created_by, notes
                   FROM strategy_versions WHERE strategy_id=? AND version=?""",
                (strategy_id, version),
            ).fetchone()
        if row is None:
            return None
        config_json = row["config_json"]
        digest = hashlib.sha256(config_json.encode("utf-8")).hexdigest()
        if digest != row["config_sha256"]:
            raise ValueError("策略版本配置哈希校验失败")
        return {
            "strategy_id": row["strategy_id"],
            "version": row["version"],
            "config": json.loads(config_json),
            "config_sha256": digest,
            "created_at": row["created_at"],
            "created_by": row["created_by"],
            "notes": row["notes"],
        }

    def get_active(self, strategy_id):
        strategy_id = self._validate_strategy_id(strategy_id)
        with self._connect() as db:
            row = db.execute(
                "SELECT active_version FROM strategy_heads WHERE strategy_id=?",
                (strategy_id,),
            ).fetchone()
        if row is None:
            return None
        return self.get_version(strategy_id, int(row["active_version"]))

    def list_versions(self, strategy_id):
        strategy_id = self._validate_strategy_id(strategy_id)
        active = self.get_active(strategy_id)
        active_version = None if active is None else active["version"]
        with self._connect() as db:
            rows = db.execute(
                """SELECT version, config_sha256, created_at, created_by, notes
                   FROM strategy_versions WHERE strategy_id=? ORDER BY version""",
                (strategy_id,),
            ).fetchall()
        return [
            {
                "strategy_id": strategy_id,
                "version": row["version"],
                "config_sha256": row["config_sha256"],
                "created_at": row["created_at"],
                "created_by": row["created_by"],
                "notes": row["notes"],
                "active": row["version"] == active_version,
            }
            for row in rows
        ]

    def record_experiment(
        self, strategy_id, version, dataset_sha256, metrics,
        *, created_by, notes="",
    ):
        strategy_id = self._validate_strategy_id(strategy_id)
        actor = _required_text(created_by, "created_by")
        if (
            not isinstance(dataset_sha256, str)
            or not _SHA256.fullmatch(dataset_sha256)
        ):
            raise ValueError("dataset_sha256必须是64位小写SHA-256")
        if self.get_version(strategy_id, version) is None:
            raise ValueError("实验引用的策略版本不存在")
        metrics_json = _canonical_json(metrics, "metrics")
        if not isinstance(notes, str) or len(notes) > 2000:
            raise ValueError("notes必须是字符串且不超过2000字符")
        experiment_id = uuid.uuid4().hex
        created_at = time.time()
        with self._connect() as db:
            db.execute(
                """INSERT INTO strategy_experiments
                   (experiment_id, strategy_id, version, dataset_sha256,
                    metrics_json, created_at, created_by, notes)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    experiment_id, strategy_id, version, dataset_sha256,
                    metrics_json, created_at, actor, notes,
                ),
            )
        return {
            "experiment_id": experiment_id,
            "strategy_id": strategy_id,
            "version": version,
            "dataset_sha256": dataset_sha256,
        }

    def list_experiments(self, strategy_id, version=None):
        strategy_id = self._validate_strategy_id(strategy_id)
        with self._connect() as db:
            if version is None:
                rows = db.execute(
                    """SELECT * FROM strategy_experiments
                       WHERE strategy_id=? ORDER BY created_at, experiment_id""",
                    (strategy_id,),
                ).fetchall()
            else:
                rows = db.execute(
                    """SELECT * FROM strategy_experiments
                       WHERE strategy_id=? AND version=?
                       ORDER BY created_at, experiment_id""",
                    (strategy_id, version),
                ).fetchall()
        return [
            {
                "experiment_id": row["experiment_id"],
                "strategy_id": row["strategy_id"],
                "version": row["version"],
                "dataset_sha256": row["dataset_sha256"],
                "metrics": json.loads(row["metrics_json"]),
                "created_at": row["created_at"],
                "created_by": row["created_by"],
                "notes": row["notes"],
            }
            for row in rows
        ]

    def list_audit_events(self, strategy_id):
        strategy_id = self._validate_strategy_id(strategy_id)
        with self._connect() as db:
            rows = db.execute(
                """SELECT event_id, action, version, previous_version,
                          actor, reason, created_at, payload_json
                   FROM strategy_audit_events
                   WHERE strategy_id=? ORDER BY created_at, event_id""",
                (strategy_id,),
            ).fetchall()
        return [
            {
                "event_id": row["event_id"],
                "action": row["action"],
                "version": row["version"],
                "previous_version": row["previous_version"],
                "actor": row["actor"],
                "reason": row["reason"],
                "created_at": row["created_at"],
                "payload": json.loads(row["payload_json"]),
            }
            for row in rows
        ]
