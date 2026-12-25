"""可审计的AI研究假设队列；所有回测作业必须经人工审批。

该队列只编排研究任务，不修改策略版本、不晋级、不部署、不触发交易。
"""
import hashlib
import hmac
import json
import math
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


_JOB_ID = re.compile(r"^[0-9a-f]{32}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_STRATEGY_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_MAX_JSON_BYTES = 2 * 1024 * 1024


def _canonical(value, label):
    try:
        encoded = json.dumps(
            value, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{label}无法规范化") from None
    if len(encoded.encode("utf-8")) > _MAX_JSON_BYTES:
        raise ValueError(f"{label}超过2MiB限制")
    return encoded


def _digest(encoded):
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _actor(value, label="actor"):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 128:
        raise ValueError(f"{label}必须是1到128字符的非空字符串")
    return value.strip()


def _now(value):
    if value is None:
        return time.time()
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ValueError("时间值无效")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("时间值无效") from None
    if not math.isfinite(result):
        raise ValueError("时间值无效")
    return result


def _validate_job_id(value):
    if not isinstance(value, str) or not _JOB_ID.fullmatch(value):
        raise ValueError("job_id无效")
    return value


class StrategyResearchQueue:
    """带人工审批、租约和审计事件的研究作业队列。"""

    def __init__(self, database_path="data/strategy_research_queue.sqlite3"):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("database_path不能为空")
        if str(database_path) == ":memory:":
            raise ValueError("研究队列需要持久化SQLite文件路径")
        self.database_path = str(Path(database_path).expanduser())
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS strategy_research_jobs (
                    job_id TEXT PRIMARY KEY,
                    report_sha256 TEXT NOT NULL,
                    report_json TEXT NOT NULL,
                    candidate_index INTEGER NOT NULL,
                    candidate_json TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN
                        ('proposed','approved','running','completed','rejected','failed')),
                    created_at REAL NOT NULL,
                    created_by TEXT NOT NULL,
                    approved_at REAL,
                    approved_by TEXT,
                    approval_json TEXT,
                    worker_id TEXT,
                    lease_expires_at REAL,
                    lease_token_sha256 TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    result_json TEXT,
                    failure_reason TEXT,
                    version INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS idx_strategy_research_jobs_queue
                    ON strategy_research_jobs(status, created_at);
                CREATE TABLE IF NOT EXISTS strategy_research_events (
                    event_id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    from_status TEXT,
                    to_status TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    payload_json TEXT NOT NULL,
                    payload_sha256 TEXT NOT NULL,
                    FOREIGN KEY(job_id) REFERENCES strategy_research_jobs(job_id)
                );
                CREATE INDEX IF NOT EXISTS idx_strategy_research_events_job
                    ON strategy_research_events(job_id, created_at);
            """)
            columns = {
                row["name"] for row in db.execute(
                    "PRAGMA table_info(strategy_research_jobs)"
                ).fetchall()
            }
            if "lease_token_sha256" not in columns:
                db.execute(
                    "ALTER TABLE strategy_research_jobs "
                    "ADD COLUMN lease_token_sha256 TEXT"
                )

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
    def _record_event(db, job_id, action, actor, old_status, new_status, payload, now):
        payload_json = _canonical(payload, "event payload")
        db.execute(
            """INSERT INTO strategy_research_events
               (event_id, job_id, action, actor, from_status, to_status,
                created_at, payload_json, payload_sha256)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                uuid.uuid4().hex, job_id, action, actor, old_status,
                new_status, now, payload_json, _digest(payload_json),
            ),
        )

    def enqueue_review_report(self, report, *, created_by, created_at=None):
        actor = _actor(created_by, "created_by")
        if not isinstance(report, dict) or report.get("status") != "success":
            raise ValueError("只能导入成功的AI复盘报告")
        if (
            report.get("automatic_strategy_update") is not False
            or report.get("strategy_change_recommended") is not False
        ):
            raise ValueError("复盘报告必须显式禁止自动修改策略")
        candidates = report.get("candidate_experiments")
        evidence = report.get("evidence")
        findings = report.get("findings")
        if (
            not isinstance(candidates, list)
            or not isinstance(evidence, list)
            or not isinstance(findings, list)
        ):
            raise ValueError("复盘报告缺少候选、证据或发现列表")
        evidence_refs = {
            item.get("trade_ref")
            for item in evidence
            if isinstance(item, dict) and isinstance(item.get("trade_ref"), str)
        }
        finding_ids = {
            item.get("finding_id")
            for item in findings
            if isinstance(item, dict) and isinstance(item.get("finding_id"), str)
        }
        report_json = _canonical(report, "review report")
        report_sha = _digest(report_json)
        now = _now(created_at)
        jobs = []
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for index, candidate in enumerate(candidates):
                if not isinstance(candidate, dict):
                    raise ValueError(f"第{index + 1}个研究候选格式无效")
                if candidate.get("auto_apply") is not False:
                    raise ValueError("研究候选必须显式禁止auto_apply")
                hypothesis = candidate.get("hypothesis")
                scope = candidate.get("scope")
                refs = candidate.get("evidence_refs")
                validation = candidate.get("required_validation")
                if (
                    not isinstance(hypothesis, str)
                    or not hypothesis.strip()
                    or not isinstance(scope, dict)
                    or not isinstance(refs, list)
                    or not refs
                    or any(not isinstance(ref, str) or not ref.strip() for ref in refs)
                    or not isinstance(validation, list)
                    or not validation
                    or any(not isinstance(item, str) or not item.strip() for item in validation)
                    or candidate.get("finding_id") not in finding_ids
                    or any(ref not in evidence_refs for ref in refs)
                ):
                    raise ValueError(f"第{index + 1}个研究候选缺少可审计证据或验证要求")
                candidate_json = _canonical(candidate, "candidate")
                job_id = hashlib.sha256(
                    f"{report_sha}:{index}:{candidate_json}".encode("utf-8")
                ).hexdigest()[:32]
                existing = db.execute(
                    "SELECT report_sha256, candidate_json FROM strategy_research_jobs WHERE job_id=?",
                    (job_id,),
                ).fetchone()
                if existing is not None:
                    if (
                        existing["report_sha256"] != report_sha
                        or existing["candidate_json"] != candidate_json
                    ):
                        raise ValueError("研究作业ID冲突")
                    jobs.append(job_id)
                    continue
                db.execute(
                    """INSERT INTO strategy_research_jobs
                       (job_id, report_sha256, report_json, candidate_index,
                        candidate_json, status, created_at, created_by)
                       VALUES (?, ?, ?, ?, ?, 'proposed', ?, ?)""",
                    (
                        job_id, report_sha, report_json, index,
                        candidate_json, now, actor,
                    ),
                )
                self._record_event(
                    db, job_id, "proposed", actor, None, "proposed",
                    {
                        "report_sha256": report_sha,
                        "candidate_index": index,
                        "evidence_refs": refs,
                    },
                    now,
                )
                jobs.append(job_id)
            db.commit()
        return {
            "status": "success",
            "report_sha256": report_sha,
            "created_or_existing_jobs": jobs,
            "count": len(jobs),
        }

    def _decode_job(self, row):
        if row is None:
            return None
        decoded = dict(row)
        decoded.pop("lease_token_sha256", None)
        return {
            **decoded,
            "report": json.loads(row["report_json"]),
            "candidate": json.loads(row["candidate_json"]),
            "approval": (
                json.loads(row["approval_json"])
                if row["approval_json"] else None
            ),
            "result": json.loads(row["result_json"]) if row["result_json"] else None,
        }

    def get_job(self, job_id):
        job_id = _validate_job_id(job_id)
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM strategy_research_jobs WHERE job_id=?",
                (job_id,),
            ).fetchone()
        return self._decode_job(row)

    def list_jobs(self, *, status=None, limit=100):
        if status is not None and (
            not isinstance(status, str) or status not in {
            "proposed", "approved", "running", "completed", "rejected", "failed",
            }
        ):
            raise ValueError("status无效")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit必须在1到1000之间")
        with self._connect() as db:
            if status is None:
                rows = db.execute(
                    "SELECT * FROM strategy_research_jobs ORDER BY created_at DESC, job_id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                rows = db.execute(
                    """SELECT * FROM strategy_research_jobs
                       WHERE status=? ORDER BY created_at DESC LIMIT ?""",
                    (status, limit),
                ).fetchall()
        return [self._decode_job(row) for row in rows]

    def approve_for_backtest(
        self,
        job_id,
        *,
        approved_by,
        strategy_id,
        candidate_version,
        dataset_sha256,
        price_market,
        strategy_registry,
        dataset_store,
        approval_note="",
        approved_at=None,
    ):
        job_id = _validate_job_id(job_id)
        actor = _actor(approved_by, "approved_by")
        if not isinstance(strategy_id, str) or not _STRATEGY_ID.fullmatch(strategy_id):
            raise ValueError("strategy_id无效")
        if (
            isinstance(candidate_version, bool)
            or not isinstance(candidate_version, int)
            or candidate_version <= 0
        ):
            raise ValueError("candidate_version必须是正整数")
        if not isinstance(dataset_sha256, str) or not _SHA256.fullmatch(dataset_sha256):
            raise ValueError("dataset_sha256无效")
        if not isinstance(price_market, str) or price_market not in {"spot", "perpetual"}:
            raise ValueError("price_market必须是spot或perpetual")
        if (
            not isinstance(approval_note, str)
            or not approval_note.strip()
            or len(approval_note.strip()) > 1000
        ):
            raise ValueError("approval_note必须是1到1000字符的非空审批理由")
        if strategy_registry is None or dataset_store is None:
            raise ValueError("审批必须提供策略注册表和数据集存储")
        version = strategy_registry.get_version(strategy_id, candidate_version)
        if version is None:
            raise ValueError("审批引用的策略版本不存在")
        dataset = dataset_store.load(dataset_sha256)
        if dataset is None:
            raise ValueError("审批引用的数据集版本不存在或哈希无效")
        approval = {
            "strategy_id": strategy_id,
            "candidate_version": candidate_version,
            "strategy_config_sha256": version["config_sha256"],
            "dataset_sha256": dataset_sha256,
            "dataset_symbol": dataset["metadata"]["symbol"],
            "dataset_interval": dataset["metadata"]["interval"],
            "price_market": price_market,
            "approval_note": approval_note.strip(),
        }
        approval_json = _canonical(approval, "approval")
        now = _now(approved_at)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT status, version FROM strategy_research_jobs WHERE job_id=?",
                (job_id,),
            ).fetchone()
            if row is None:
                raise ValueError("研究作业不存在")
            if row["status"] != "proposed":
                raise ValueError("只有待审批研究作业可以批准")
            db.execute(
                """UPDATE strategy_research_jobs
                   SET status='approved', approved_at=?, approved_by=?,
                       approval_json=?, version=version+1
                   WHERE job_id=? AND status='proposed' AND version=?""",
                (now, actor, approval_json, job_id, row["version"]),
            )
            self._record_event(
                db, job_id, "approved_for_backtest", actor,
                "proposed", "approved", approval, now,
            )
            db.commit()
        return self.get_job(job_id)

    def reject(self, job_id, *, rejected_by, reason, rejected_at=None):
        job_id = _validate_job_id(job_id)
        actor = _actor(rejected_by, "rejected_by")
        reason = _actor(reason, "reason")
        now = _now(rejected_at)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT status, version FROM strategy_research_jobs WHERE job_id=?",
                (job_id,),
            ).fetchone()
            if row is None:
                raise ValueError("研究作业不存在")
            if row["status"] != "proposed":
                raise ValueError("只有待审批研究作业可以拒绝")
            db.execute(
                """UPDATE strategy_research_jobs
                   SET status='rejected', failure_reason=?, version=version+1
                   WHERE job_id=? AND status='proposed' AND version=?""",
                (reason, job_id, row["version"]),
            )
            self._record_event(
                db, job_id, "rejected", actor, "proposed", "rejected",
                {"reason": reason}, now,
            )
            db.commit()
        return self.get_job(job_id)

    def claim_next(self, *, worker_id, lease_seconds=900, now=None):
        worker = _actor(worker_id, "worker_id")
        if (
            isinstance(lease_seconds, bool)
            or not isinstance(lease_seconds, int)
            or not 30 <= lease_seconds <= 86_400
        ):
            raise ValueError("lease_seconds必须在30到86400之间")
        now = _now(now)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT * FROM strategy_research_jobs
                   WHERE status='approved'
                      OR (status='running' AND lease_expires_at<=?)
                   ORDER BY created_at ASC, job_id ASC LIMIT 1""",
                (now,),
            ).fetchone()
            if row is None:
                db.commit()
                return None
            old_status = row["status"]
            new_attempts = row["attempts"] + 1
            lease_until = now + lease_seconds
            lease_token = secrets.token_urlsafe(32)
            lease_digest = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
            updated = db.execute(
                """UPDATE strategy_research_jobs
                   SET status='running', worker_id=?, lease_expires_at=?,
                       lease_token_sha256=?, attempts=?, version=version+1
                   WHERE job_id=? AND version=?""",
                (
                    worker, lease_until, lease_digest, new_attempts,
                    row["job_id"], row["version"],
                ),
            )
            if updated.rowcount != 1:
                raise ValueError("研究作业并发认领冲突")
            self._record_event(
                db, row["job_id"],
                "claimed" if old_status == "approved" else "lease_reclaimed",
                worker, old_status, "running",
                {"lease_expires_at": lease_until, "attempt": new_attempts},
                now,
            )
            db.commit()
        claimed = self.get_job(row["job_id"])
        claimed["lease_token"] = lease_token
        return claimed

    @staticmethod
    def _verify_lease_token(token, stored_digest):
        if not isinstance(token, str) or not 32 <= len(token) <= 256:
            raise ValueError("当前worker没有该研究作业的有效租约")
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        if not isinstance(stored_digest, str) or not hmac.compare_digest(
            digest, stored_digest,
        ):
            raise ValueError("当前worker没有该研究作业的有效租约")

    def complete(
        self, job_id, *, worker_id, lease_token, result, completed_at=None,
    ):
        job_id = _validate_job_id(job_id)
        worker = _actor(worker_id, "worker_id")
        if not isinstance(result, dict):
            raise ValueError("result必须是对象")
        now = _now(completed_at)
        result_json = _canonical(result, "result")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT status, worker_id, lease_expires_at,
                          lease_token_sha256, approval_json, version
                   FROM strategy_research_jobs WHERE job_id=?""",
                (job_id,),
            ).fetchone()
            if row is None:
                raise ValueError("研究作业不存在")
            if (
                row["status"] != "running"
                or row["worker_id"] != worker
                or row["lease_expires_at"] is None
                or row["lease_expires_at"] <= now
            ):
                raise ValueError("当前worker没有该研究作业的有效租约")
            self._verify_lease_token(lease_token, row["lease_token_sha256"])
            approval = json.loads(row["approval_json"])
            if (
                result.get("strategy_id") != approval["strategy_id"]
                or result.get("strategy_version") != approval["candidate_version"]
                or result.get("strategy_config_sha256") != approval["strategy_config_sha256"]
                or result.get("price_market") != approval["price_market"]
            ):
                raise ValueError("回测结果策略版本或行情市场与审批内容不一致")
            experiment_ids = result.get("experiment_ids")
            if (
                not isinstance(experiment_ids, list)
                or not experiment_ids
                or any(not isinstance(item, str) or not item.strip() for item in experiment_ids)
            ):
                raise ValueError("回测结果必须包含有效experiment_ids")
            if result.get("dataset_sha256") != approval["dataset_sha256"]:
                raise ValueError("回测结果数据集哈希与审批版本不一致")
            if result.get("automatic_strategy_update") is not False:
                raise ValueError("研究结果必须显式禁止自动策略更新")
            if result.get("deployment_authorized") is not False:
                raise ValueError("研究结果必须显式禁止部署")
            if result.get("strategy_promotion_authorized") is not False:
                raise ValueError("研究结果必须显式禁止策略晋级")
            db.execute(
                """UPDATE strategy_research_jobs
                   SET status='completed', result_json=?, worker_id=NULL,
                       lease_expires_at=NULL, lease_token_sha256=NULL,
                       version=version+1
                   WHERE job_id=? AND status='running' AND worker_id=? AND version=?""",
                (result_json, job_id, worker, row["version"]),
            )
            self._record_event(
                db, job_id, "completed", worker, "running", "completed",
                {
                    "dataset_sha256": approval["dataset_sha256"],
                    "experiment_ids": experiment_ids,
                    "result_sha256": _digest(result_json),
                    "automatic_strategy_update": False,
                    "deployment_authorized": False,
                    "strategy_promotion_authorized": False,
                },
                now,
            )
            db.commit()
        return self.get_job(job_id)

    def fail(
        self, job_id, *, worker_id, lease_token, reason, failed_at=None,
    ):
        job_id = _validate_job_id(job_id)
        worker = _actor(worker_id, "worker_id")
        reason = _actor(reason, "reason")
        now = _now(failed_at)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT status, worker_id, lease_expires_at,
                          lease_token_sha256, version
                   FROM strategy_research_jobs WHERE job_id=?""",
                (job_id,),
            ).fetchone()
            if row is None:
                raise ValueError("研究作业不存在")
            if (
                row["status"] != "running"
                or row["worker_id"] != worker
                or row["lease_expires_at"] is None
                or row["lease_expires_at"] <= now
            ):
                raise ValueError("当前worker没有该研究作业的有效租约")
            self._verify_lease_token(lease_token, row["lease_token_sha256"])
            db.execute(
                """UPDATE strategy_research_jobs
                   SET status='failed', failure_reason=?, worker_id=NULL,
                       lease_expires_at=NULL, lease_token_sha256=NULL,
                       version=version+1
                   WHERE job_id=? AND status='running' AND worker_id=? AND version=?""",
                (reason, job_id, worker, row["version"]),
            )
            self._record_event(
                db, job_id, "failed", worker, "running", "failed",
                {"reason": reason}, now,
            )
            db.commit()
        return self.get_job(job_id)

    def retry_failed(self, job_id, *, retried_by, reason, retried_at=None):
        job_id = _validate_job_id(job_id)
        actor = _actor(retried_by, "retried_by")
        reason = _actor(reason, "reason")
        now = _now(retried_at)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT status, version FROM strategy_research_jobs WHERE job_id=?",
                (job_id,),
            ).fetchone()
            if row is None:
                raise ValueError("研究作业不存在")
            if row["status"] != "failed":
                raise ValueError("只有失败作业可以人工重新排队")
            db.execute(
                """UPDATE strategy_research_jobs
                   SET status='approved', failure_reason=NULL, version=version+1
                   WHERE job_id=? AND status='failed' AND version=?""",
                (job_id, row["version"]),
            )
            self._record_event(
                db, job_id, "retry_approved", actor, "failed", "approved",
                {"reason": reason}, now,
            )
            db.commit()
        return self.get_job(job_id)

    def list_events(self, job_id):
        job_id = _validate_job_id(job_id)
        with self._connect() as db:
            rows = db.execute(
                """SELECT * FROM strategy_research_events
                   WHERE job_id=? ORDER BY rowid ASC""",
                (job_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def verify_integrity(self):
        errors = []
        with self._connect() as db:
            integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                errors.append(f"sqlite_integrity:{integrity}")
            jobs = db.execute(
                """SELECT job_id, report_sha256, report_json, candidate_index,
                          candidate_json, approval_json, result_json
                   FROM strategy_research_jobs"""
            ).fetchall()
            events = db.execute(
                """SELECT event_id, job_id, action, payload_json, payload_sha256
                   FROM strategy_research_events"""
            ).fetchall()
        event_map = {}
        for row in events:
            if _digest(row["payload_json"]) != row["payload_sha256"]:
                errors.append(f"event_hash:{row['event_id']}")
            event_map[(row["job_id"], row["action"])] = row["payload_json"]
        for row in jobs:
            if _digest(row["report_json"]) != row["report_sha256"]:
                errors.append(f"report_hash:{row['job_id']}")
            expected_job_id = hashlib.sha256(
                f"{row['report_sha256']}:{row['candidate_index']}:{row['candidate_json']}".encode("utf-8")
            ).hexdigest()[:32]
            if expected_job_id != row["job_id"]:
                errors.append(f"job_identity:{row['job_id']}")
            for field in ("candidate_json", "approval_json", "result_json"):
                value = row[field]
                if value:
                    try:
                        _canonical(json.loads(value), field)
                    except (ValueError, TypeError):
                        errors.append(f"json:{row['job_id']}:{field}")
            if row["approval_json"] and event_map.get(
                (row["job_id"], "approved_for_backtest")
            ) != row["approval_json"]:
                errors.append(f"approval_event:{row['job_id']}")
            if row["result_json"]:
                completed_event = event_map.get((row["job_id"], "completed"))
                try:
                    completed_payload = json.loads(completed_event) if completed_event else {}
                except (TypeError, ValueError):
                    completed_payload = {}
                if completed_payload.get("result_sha256") != _digest(row["result_json"]):
                    errors.append(f"result_event:{row['job_id']}")
        return {
            "valid": not errors,
            "job_count": len(jobs),
            "event_count": len(events),
            "errors": errors,
        }
