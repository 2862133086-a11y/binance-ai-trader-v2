"""策略研究作业队列人工审批、租约和审计测试。"""

import hashlib
import json
import sqlite3

import pytest

from backend.strategy.registry import StrategyRegistry
from backend.strategy.research_queue import StrategyResearchQueue
from backend.market_data.synchronized_funding_dataset import (
    SynchronizedFundingDatasetStore,
)
from backend.trading.ai_review_report import generate_ai_review_report


def losing_trade(trade_id):
    return {
        "trade_id": trade_id,
        "symbol": "BTCUSDT",
        "side": "long",
        "is_altcoin": False,
        "reason": "stop_loss",
        "quantity": 1,
        "entry_price": 100,
        "entry_reference_price": 99.9,
        "exit_price": 98,
        "exit_reference_price": 98.1,
        "stop_loss": 99,
        "take_profit": 110,
        "gross_pnl": -2,
        "entry_fee": 0.1,
        "exit_fee": 0.098,
        "fees": 0.198,
        "entry_slippage": 0.1,
        "exit_slippage": 0.1,
        "net_pnl": -2.198,
    }


def make_report():
    return generate_ai_review_report(
        [losing_trade(f"trade-{i}") for i in range(3)],
        minimum_cluster_size=3,
        generated_at="2026-12-25T00:00:00Z",
    )


def make_approval_stores(tmp_path):
    registry = StrategyRegistry(str(tmp_path / "registry.sqlite3"))
    version = registry.register_candidate(
        "trend", {"ema_period": 20}, created_by="research-reviewer",
    )
    dataset_store = SynchronizedFundingDatasetStore(
        str(tmp_path / "datasets.sqlite3")
    )
    core = {
        "metadata": {
            "symbol": "BTCUSDT",
            "interval": "5m",
            "start_time_ms": 1_700_000_000_000,
            "end_time_ms": 1_700_000_300_000,
        },
        "candles": [{"open_time": 1_700_000_000_000}],
    }
    encoded = json.dumps(
        core, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    dataset_store.save({
        "status": "success",
        "dataset_sha256": digest,
        **core,
    }, created_at=100)
    return registry, dataset_store, version, digest


def enqueue(queue):
    return queue.enqueue_review_report(
        make_report(), created_by="ai-review", created_at=100,
    )["created_or_existing_jobs"][0]


def approve(queue, job_id, stores, digest, *, approved_at=200):
    registry, dataset_store, version = stores
    return queue.approve_for_backtest(
        job_id,
        approved_by="human-reviewer",
        strategy_id="trend",
        candidate_version=version["version"],
        dataset_sha256=digest,
        price_market="spot",
        strategy_registry=registry,
        dataset_store=dataset_store,
        approval_note="人工批准进入样本外回测",
        approved_at=approved_at,
    )


def test_enqueue_review_report_is_idempotent_and_evidence_bound(tmp_path):
    queue = StrategyResearchQueue(str(tmp_path / "queue.sqlite3"))
    report = make_report()
    first = queue.enqueue_review_report(
        report, created_by="ai-review", created_at=100,
    )
    second = queue.enqueue_review_report(
        report, created_by="ai-review", created_at=101,
    )

    assert first["count"] == 1
    assert second["created_or_existing_jobs"] == first["created_or_existing_jobs"]
    job = queue.get_job(first["created_or_existing_jobs"][0])
    assert job["status"] == "proposed"
    assert job["candidate"]["auto_apply"] is False
    assert job["candidate"]["evidence_refs"] == ["trade-0", "trade-1", "trade-2"]
    assert queue.verify_integrity()["valid"] is True


def test_rejects_review_report_with_unbound_evidence_or_auto_apply(tmp_path):
    queue = StrategyResearchQueue(str(tmp_path / "queue.sqlite3"))
    report = make_report()
    report["candidate_experiments"][0]["evidence_refs"] = ["unknown-trade"]
    with pytest.raises(ValueError, match="可审计证据"):
        queue.enqueue_review_report(report, created_by="ai-review")

    report = make_report()
    report["candidate_experiments"][0]["auto_apply"] = True
    with pytest.raises(ValueError, match="auto_apply"):
        queue.enqueue_review_report(report, created_by="ai-review")


def test_human_approval_claim_and_completion_never_promote_or_deploy(tmp_path):
    queue = StrategyResearchQueue(str(tmp_path / "queue.sqlite3"))
    job_id = enqueue(queue)
    registry, dataset_store, version, digest = make_approval_stores(tmp_path)
    approved = approve(
        queue, job_id, (registry, dataset_store, version), digest,
    )

    assert approved["status"] == "approved"
    assert approved["approved_by"] == "human-reviewer"
    claimed = queue.claim_next(worker_id="backtest-worker", now=201)
    assert claimed["job_id"] == job_id
    assert len(claimed["lease_token"]) >= 32
    assert "lease_token_sha256" not in claimed
    with sqlite3.connect(queue.database_path) as db:
        stored_digest = db.execute(
            "SELECT lease_token_sha256 FROM strategy_research_jobs WHERE job_id=?",
            (job_id,),
        ).fetchone()[0]
    assert stored_digest == hashlib.sha256(
        claimed["lease_token"].encode("utf-8")
    ).hexdigest()
    assert stored_digest != claimed["lease_token"]
    assert claimed["status"] == "running"
    with pytest.raises(ValueError, match="有效租约"):
        queue.complete(
            job_id, worker_id="backtest-worker",
            lease_token="x" * 64, completed_at=202,
            result={"invalid": True},
        )
    assert claimed["attempts"] == 1

    result = queue.complete(
        job_id,
        worker_id="backtest-worker",
        lease_token=claimed["lease_token"],
        completed_at=202,
        result={
            "strategy_id": "trend",
            "strategy_version": version["version"],
            "strategy_config_sha256": version["config_sha256"],
            "dataset_sha256": digest,
            "price_market": "spot",
            "experiment_ids": ["experiment-1"],
            "automatic_strategy_update": False,
            "deployment_authorized": False,
            "strategy_promotion_authorized": False,
        },
    )

    assert result["status"] == "completed"
    with sqlite3.connect(queue.database_path) as db:
        cleared_digest = db.execute(
            "SELECT lease_token_sha256 FROM strategy_research_jobs WHERE job_id=?",
            (job_id,),
        ).fetchone()[0]
    assert cleared_digest is None
    assert result["result"]["automatic_strategy_update"] is False
    assert result["result"]["deployment_authorized"] is False
    assert [item["action"] for item in queue.list_events(job_id)] == [
        "proposed", "approved_for_backtest", "claimed", "completed",
    ]
    assert queue.verify_integrity()["valid"] is True


def test_worker_lease_expiry_reclaims_job_and_blocks_stale_worker(tmp_path):
    queue = StrategyResearchQueue(str(tmp_path / "queue.sqlite3"))
    job_id = enqueue(queue)
    registry, dataset_store, version, digest = make_approval_stores(tmp_path)
    approve(queue, job_id, (registry, dataset_store, version), digest)
    first_claim = queue.claim_next(
        worker_id="worker-a", now=201, lease_seconds=30,
    )

    with pytest.raises(ValueError, match="有效租约"):
        queue.fail(
            job_id, worker_id="worker-a",
            lease_token=first_claim["lease_token"],
            reason="late worker", failed_at=231,
        )

    reclaimed = queue.claim_next(worker_id="worker-a", now=231, lease_seconds=30)
    assert reclaimed["worker_id"] == "worker-a"
    with pytest.raises(ValueError, match="有效租约"):
        queue.fail(
            job_id, worker_id="worker-a",
            lease_token=first_claim["lease_token"],
            reason="stale token replay", failed_at=232,
        )
    assert reclaimed["lease_token"] != first_claim["lease_token"]
    assert reclaimed["attempts"] == 2
    failed = queue.fail(
        job_id, worker_id="worker-a",
        lease_token=reclaimed["lease_token"],
        reason="backtest process failed", failed_at=232,
    )
    assert failed["status"] == "failed"
    retried = queue.retry_failed(
        job_id, retried_by="human-reviewer",
        reason="修复数据后重新排队", retried_at=233,
    )
    assert retried["status"] == "approved"


def test_approval_requires_existing_strategy_version_and_dataset(tmp_path):
    queue = StrategyResearchQueue(str(tmp_path / "queue.sqlite3"))
    job_id = enqueue(queue)
    registry, dataset_store, version, digest = make_approval_stores(tmp_path)

    with pytest.raises(ValueError, match="策略版本不存在"):
        queue.approve_for_backtest(
            job_id,
            approved_by="reviewer",
            strategy_id="trend",
            candidate_version=99,
            dataset_sha256=digest,
            price_market="spot",
            strategy_registry=registry,
            dataset_store=dataset_store,
            approval_note="测试审批",
        )
    with pytest.raises(ValueError, match="数据集版本不存在"):
        queue.approve_for_backtest(
            job_id,
            approved_by="reviewer",
            strategy_id="trend",
            candidate_version=version["version"],
            dataset_sha256="0" * 64,
            price_market="spot",
            strategy_registry=registry,
            dataset_store=dataset_store,
            approval_note="测试审批",
        )
    assert queue.get_job(job_id)["status"] == "proposed"


def test_rejects_completed_result_for_different_dataset_or_auto_promotion(tmp_path):
    queue = StrategyResearchQueue(str(tmp_path / "queue.sqlite3"))
    job_id = enqueue(queue)
    registry, dataset_store, version, digest = make_approval_stores(tmp_path)
    approve(queue, job_id, (registry, dataset_store, version), digest)
    claimed = queue.claim_next(worker_id="worker", now=201)

    with pytest.raises(ValueError, match="数据集哈希"):
        queue.complete(
            job_id,
            worker_id="worker",
            lease_token=claimed["lease_token"],
            completed_at=202,
            result={
                "strategy_id": "trend",
                "strategy_version": version["version"],
                "strategy_config_sha256": version["config_sha256"],
                "dataset_sha256": "f" * 64,
                "price_market": "spot",
                "experiment_ids": ["exp"],
                "automatic_strategy_update": False,
                "deployment_authorized": False,
            "strategy_promotion_authorized": False,
            },
        )
    with pytest.raises(ValueError, match="自动策略更新"):
        queue.complete(
            job_id,
            worker_id="worker",
            lease_token=claimed["lease_token"],
            completed_at=202,
            result={
                "strategy_id": "trend",
                "strategy_version": version["version"],
                "strategy_config_sha256": version["config_sha256"],
                "dataset_sha256": digest,
                "price_market": "spot",
                "experiment_ids": ["exp"],
                "automatic_strategy_update": True,
                "deployment_authorized": False,
            "strategy_promotion_authorized": False,
            },
        )


def test_queue_integrity_detects_tampered_candidate_and_audit_payload(tmp_path):
    import sqlite3

    queue = StrategyResearchQueue(str(tmp_path / "queue.sqlite3"))
    job_id = enqueue(queue)
    assert queue.verify_integrity()["valid"] is True

    with sqlite3.connect(queue.database_path) as db:
        db.execute(
            "UPDATE strategy_research_jobs SET candidate_json=? WHERE job_id=?",
            ('{"auto_apply":true}', job_id),
        )
    result = queue.verify_integrity()
    assert result["valid"] is False
    assert any(
        item.startswith("job_identity:")
        for item in result["errors"]
    )


def test_human_can_reject_proposed_research_job_with_audited_reason(tmp_path):
    queue = StrategyResearchQueue(str(tmp_path / "queue.sqlite3"))
    job_id = enqueue(queue)

    result = queue.reject(
        job_id,
        rejected_by="research-reviewer",
        reason="证据样本不足，不进入回测",
        rejected_at=101,
    )

    assert result["status"] == "rejected"
    assert result["failure_reason"] == "证据样本不足，不进入回测"
    assert queue.list_jobs(status="rejected")[0]["job_id"] == job_id
    assert queue.verify_integrity()["valid"] is True


def test_queue_migrates_legacy_schema_with_running_worker_leases(tmp_path):
    path = tmp_path / "legacy-queue.sqlite3"
    StrategyResearchQueue(str(path))
    with sqlite3.connect(path) as db:
        db.execute(
            "ALTER TABLE strategy_research_jobs DROP COLUMN lease_token_sha256"
        )
    StrategyResearchQueue(str(path))
    with sqlite3.connect(path) as db:
        columns = {
            row[1] for row in db.execute(
                "PRAGMA table_info(strategy_research_jobs)"
            ).fetchall()
        }
    assert "lease_token_sha256" in columns
