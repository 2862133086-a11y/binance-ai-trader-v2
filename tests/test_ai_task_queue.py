"""持久化AI研究任务队列测试。"""
import threading

import pytest

from backend.ai.task_queue import ResearchTaskQueue


def make_queue(tmp_path):
    return ResearchTaskQueue(str(tmp_path / "research.sqlite3"))


def test_enqueue_is_idempotent_and_rejects_payload_collision(tmp_path):
    queue = make_queue(tmp_path)
    first = queue.enqueue("脱敏研究提示", task_id="same", now=10)
    second = queue.enqueue("脱敏研究提示", task_id="same", now=11)
    assert first.task_id == second.task_id
    assert second.status == "pending"
    with pytest.raises(ValueError, match="不同提示词"):
        queue.enqueue("另一个提示", task_id="same", now=12)


def test_claim_complete_requires_current_lease_and_research_only_result(tmp_path):
    queue = make_queue(tmp_path)
    queue.enqueue("仅研究", task_id="task-1", now=10)
    claimed = queue.claim(worker_id="worker-a", now=11, lease_seconds=30)
    assert claimed.status == "running"
    assert claimed.attempts == 1
    assert claimed.worker_id == "worker-a"
    result = {
        "text": "结论需人工审核",
        "research_only": True,
        "trading_authorized": False,
    }
    assert not queue.complete("task-1", "wrong-token", result, now=12)
    assert not queue.complete("task-1", claimed.lease_token, result, now=50)
    assert queue.complete("task-1", claimed.lease_token, result, now=12)
    saved = queue.get("task-1")
    assert saved.status == "succeeded"
    assert saved.result["trading_authorized"] is False


def test_retryable_failure_requeues_but_attempts_are_bounded(tmp_path):
    queue = make_queue(tmp_path)
    queue.enqueue("研究", task_id="retry", now=1, max_attempts=2)
    first = queue.claim(worker_id="a", now=2)
    assert queue.fail("retry", first.lease_token, "临时网络错误", retryable=True, now=3)
    second = queue.claim(worker_id="b", now=4)
    assert second.attempts == 2
    assert queue.fail("retry", second.lease_token, "仍然失败", retryable=True, now=5)
    assert queue.get("retry").status == "failed"
    assert queue.claim(worker_id="c", now=6) is None


def test_expired_lease_is_reclaimed_and_old_worker_cannot_complete(tmp_path):
    queue = make_queue(tmp_path)
    queue.enqueue("研究", task_id="lease", now=1)
    old = queue.claim(worker_id="old", now=2, lease_seconds=5)
    new = queue.claim(worker_id="new", now=8, lease_seconds=5)
    assert new.attempts == 2
    result = {"text": "old", "research_only": True, "trading_authorized": False}
    assert not queue.complete("lease", old.lease_token, result, now=9)
    assert queue.complete("lease", new.lease_token, result, now=9)


def test_result_cannot_claim_trading_authority(tmp_path):
    queue = make_queue(tmp_path)
    queue.enqueue("研究", task_id="safe", now=1)
    task = queue.claim(worker_id="worker", now=2)
    with pytest.raises(ValueError, match="trading_authorized"):
        queue.complete(
            "safe",
            task.lease_token,
            {"text": "do trade", "research_only": True, "trading_authorized": True},
            now=3,
        )


def test_prompt_and_result_lengths_are_bounded(tmp_path):
    queue = ResearchTaskQueue(
        str(tmp_path / "bounded.sqlite3"),
        max_prompt_characters=4,
        max_result_characters=4,
    )
    with pytest.raises(ValueError, match="长度"):
        queue.enqueue("12345", task_id="long")
    queue.enqueue("1234", task_id="ok", now=1)
    task = queue.claim(worker_id="worker", now=2)
    with pytest.raises(ValueError, match="超过长度"):
        queue.complete(
            "ok",
            task.lease_token,
            {"text": "12345", "research_only": True, "trading_authorized": False},
            now=3,
        )


def test_concurrent_claims_do_not_claim_same_task(tmp_path):
    queue = make_queue(tmp_path)
    queue.enqueue("唯一任务", task_id="one", now=1)
    claimed = []
    barrier = threading.Barrier(2)

    def worker(name):
        barrier.wait()
        claimed.append(queue.claim(worker_id=name, now=2))

    threads = [threading.Thread(target=worker, args=(name,)) for name in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(item is not None for item in claimed) == 1
