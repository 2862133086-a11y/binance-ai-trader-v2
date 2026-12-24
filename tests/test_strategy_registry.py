"""策略版本注册、实验登记和审批治理测试。"""

import hashlib
import sqlite3

import pytest

from backend.strategy.registry import StrategyRegistry


def test_registry_creates_immutable_candidates_and_promotes_with_audit(tmp_path):
    registry = StrategyRegistry(tmp_path / "registry.sqlite3")
    first = registry.register_candidate(
        "trend_following", {"trend_short_period": 20, "atr_multiplier": 1.5},
        created_by="researcher", notes="baseline",
    )
    second = registry.register_candidate(
        "trend_following", {"trend_short_period": 18, "atr_multiplier": 1.7},
        created_by="researcher", notes="candidate",
    )
    assert (first["version"], second["version"]) == (1, 2)
    assert registry.get_active("trend_following") is None

    promoted = registry.promote(
        "trend_following", 1, approved_by="operator",
        expected_active_version=None, reason="manual review passed",
    )
    assert promoted["active_version"] == 1
    assert registry.get_active("trend_following")["config"]["trend_short_period"] == 20

    with pytest.raises(RuntimeError, match="版本冲突"):
        registry.promote(
            "trend_following", 2, approved_by="operator",
            expected_active_version=None, reason="stale approval",
        )

    registry.promote(
        "trend_following", 2, approved_by="operator",
        expected_active_version=1, reason="candidate reviewed",
    )
    rollback = registry.rollback(
        "trend_following", 1, approved_by="operator",
        expected_active_version=2, reason="performance regression",
    )
    assert rollback["action"] == "rollback"
    assert registry.get_active("trend_following")["version"] == 1

    events = registry.list_audit_events("trend_following")
    assert [event["action"] for event in events] == [
        "candidate_created", "candidate_created", "promote", "promote", "rollback",
    ]
    assert events[-1]["previous_version"] == 2
    assert events[-1]["actor"] == "operator"


def test_registry_records_experiments_against_exact_version_and_dataset(tmp_path):
    registry = StrategyRegistry(tmp_path / "registry.sqlite3")
    candidate = registry.register_candidate(
        "mean_reversion", {"lookback": 30}, created_by="researcher",
    )
    dataset_hash = hashlib.sha256(b"immutable dataset").hexdigest()
    recorded = registry.record_experiment(
        "mean_reversion", candidate["version"], dataset_hash,
        {"net_return_pct": -2.5, "max_drawdown_pct": 4.0, "trades": 18},
        created_by="backtest-worker", notes="out-of-sample fold",
    )
    experiments = registry.list_experiments("mean_reversion", version=1)
    assert experiments[0]["experiment_id"] == recorded["experiment_id"]
    assert experiments[0]["dataset_sha256"] == dataset_hash
    assert experiments[0]["metrics"]["trades"] == 18


def test_registry_rejects_unapproved_or_invalid_candidate_operations(tmp_path):
    registry = StrategyRegistry(tmp_path / "registry.sqlite3")
    with pytest.raises(ValueError, match="小写字母"):
        registry.register_candidate("Trend", {"x": 1}, created_by="researcher")
    with pytest.raises(ValueError, match="created_by"):
        registry.register_candidate("trend", {"x": 1}, created_by=" ")
    with pytest.raises(ValueError, match="非有限数字"):
        registry.register_candidate("trend", {"x": float("nan")}, created_by="researcher")
    with pytest.raises(ValueError, match="不存在"):
        registry.promote(
            "trend", 1, approved_by="operator",
            expected_active_version=None, reason="reviewed",
        )
    candidate = registry.register_candidate(
        "trend", {"x": 1}, created_by="researcher",
    )
    with pytest.raises(ValueError, match="64位"):
        registry.record_experiment(
            "trend", candidate["version"], "bad-hash", {},
            created_by="worker",
        )


def test_registry_persists_versions_across_instances_and_hash_detects_tampering(tmp_path):
    path = tmp_path / "registry.sqlite3"
    first = StrategyRegistry(path)
    first.register_candidate("trend", {"x": 1}, created_by="researcher")
    second = StrategyRegistry(path)
    assert second.get_version("trend", 1)["config"] == {"x": 1}

    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE strategy_versions SET config_json=? WHERE strategy_id='trend'",
            ('{"x":2}',),
        )
        db.commit()
    with pytest.raises(ValueError, match="哈希校验失败"):
        second.get_version("trend", 1)
