"""人工审批现货Walk-forward研究Worker集成测试。"""

import hashlib
import json

from backend.market_data.synchronized_funding_dataset import (
    SynchronizedFundingDatasetStore,
)
from backend.strategy.registry import StrategyRegistry
from backend.strategy.research_queue import StrategyResearchQueue
from backend.strategy.research_worker import StrategyResearchWorker
from backend.trading.ai_review_report import generate_ai_review_report


BASE = 1_700_000_100_000
STEP = 300_000


def make_report():
    trades = []
    for index in range(3):
        trades.append({
            "trade_id": f"evidence-{index}",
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
        })
    return generate_ai_review_report(
        trades, minimum_cluster_size=3,
        generated_at="2026-12-25T00:00:00Z",
    )


class MemoryDatasetStore:
    def __init__(self, dataset):
        self.dataset = dataset

    def load(self, digest):
        if digest != self.dataset["dataset_sha256"]:
            return None
        return self.dataset


def make_dataset():
    candles = []
    for index in range(900):
        open_time = BASE + index * STEP
        close = 100 + index * 0.01
        spot = {
            "open_time": open_time,
            "close_time": open_time + STEP - 1,
            "open": close - 0.1,
            "high": close + 0.5,
            "low": close - 0.5,
            "close": close,
            "volume": 1000.0,
        }
        perpetual = dict(spot)
        perpetual["close"] = close + 0.02
        candles.append({
            "open_time": open_time,
            "close_time": open_time + STEP - 1,
            "spot": spot,
            "perpetual": perpetual,
            "basis": {"close_rate": 0.0002},
            "funding_events": [],
        })
    metadata = {
        "symbol": "BTCUSDT",
        "interval": "5m",
        "start_time_ms": BASE,
        "end_time_ms": BASE + (len(candles) - 1) * STEP + STEP - 1,
    }
    core = {"metadata": metadata, "candles": candles}
    encoded = json.dumps(
        core, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return {"status": "success", "dataset_sha256": digest, **core}


def test_research_worker_runs_approved_baseline_and_candidate_spot_backtests(tmp_path):
    registry = StrategyRegistry(str(tmp_path / "registry.sqlite3"))
    baseline = registry.register_candidate(
        "trend", {"threshold": 1}, created_by="reviewer",
    )
    candidate = registry.register_candidate(
        "trend", {"threshold": 2}, created_by="reviewer",
    )
    dataset = make_dataset()
    dataset_store = MemoryDatasetStore(dataset)
    queue = StrategyResearchQueue(str(tmp_path / "queue.sqlite3"))
    job_id = queue.enqueue_review_report(
        make_report(), created_by="ai-review",
    )["created_or_existing_jobs"][0]
    queue.approve_for_backtest(
        job_id,
        approved_by="human-reviewer",
        strategy_id="trend",
        baseline_version=baseline["version"],
        candidate_version=candidate["version"],
        dataset_sha256=dataset["dataset_sha256"],
        price_market="spot",
        strategy_registry=registry,
        dataset_store=dataset_store,
        approval_note="验证AI提出的入场过滤假设",
    )

    worker = StrategyResearchWorker(
        queue=queue,
        strategy_registry=registry,
        dataset_store=dataset_store,
        strategy_builders={
            "trend": lambda config: (lambda history: "hold"),
        },
        warmup_candles=100,
        test_candles=100,
        minimum_folds=3,
    )
    result = worker.run_once(worker_id="research-worker")

    assert result["status"] == "completed"
    job = queue.get_job(job_id)
    assert job["status"] == "completed"
    assert len(job["result"]["experiment_ids"]) == 2
    assert job["result"]["dataset_sha256"] == dataset["dataset_sha256"]
    assert job["result"]["price_market"] == "spot"
    assert job["result"]["automatic_strategy_update"] is False
    assert job["result"]["deployment_authorized"] is False
    assert job["result"]["strategy_promotion_authorized"] is False
    assert len(registry.list_experiments("trend")) == 2
    assert queue.verify_integrity()["valid"] is True


def test_research_worker_does_not_claim_when_queue_is_empty(tmp_path):
    registry = StrategyRegistry(str(tmp_path / "registry.sqlite3"))
    queue = StrategyResearchQueue(str(tmp_path / "queue.sqlite3"))
    worker = StrategyResearchWorker(
        queue=queue,
        strategy_registry=registry,
        dataset_store=MemoryDatasetStore(make_dataset()),
        strategy_builders={"trend": lambda config: (lambda history: "hold")},
    )

    result = worker.run_once(worker_id="research-worker")
    assert result == {"status": "idle", "worker_id": "research-worker"}


def test_research_worker_enforces_conservative_spot_only_risk_defaults(tmp_path):
    registry = StrategyRegistry(str(tmp_path / "registry.sqlite3"))
    queue = StrategyResearchQueue(str(tmp_path / "queue.sqlite3"))
    worker = StrategyResearchWorker(
        queue=queue,
        strategy_registry=registry,
        dataset_store=MemoryDatasetStore(make_dataset()),
        strategy_builders={"trend": lambda config: (lambda history: "hold")},
    )

    assert worker.fee_rate == 0.001
    assert worker.slippage_rate == 0.0005
    assert worker.lease_seconds == 86_400
