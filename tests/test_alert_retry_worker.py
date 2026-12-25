import pytest

from backend.market_data.alert_audit_log import AlertAuditError, SQLiteAlertAuditLog
from backend.market_data.alert_retry_worker import AlertRetryWorker


def _event():
    return {"category": "risk", "severity": "critical", "symbol": "BTCUSDT",
            "message": "risk alert", "details": {}, "fingerprint": "b" * 64}


def test_retry_worker_uses_backoff_and_preserves_original_failure(tmp_path):
    now = [100.0]
    calls = []
    def notifier(payload):
        calls.append(payload)
        if len(calls) <= 2:
            raise RuntimeError("temporary api_key=retry-secret outage")
    log = SQLiteAlertAuditLog(tmp_path / "alerts.sqlite3", notifier=notifier, clock=lambda: now[0])
    with pytest.raises(RuntimeError):
        log(_event())
    original = log.list_events(delivery_status="failed")[0]
    scheduled = log.schedule_retry(original["id"], max_attempts=3, initial_delay_seconds=5)
    assert scheduled["status"] == "pending"
    worker = AlertRetryWorker(log, lease_seconds=10, base_delay_seconds=10, maximum_delay_seconds=30)
    assert worker.run_once()["processed"] == 0
    now[0] = 105.0
    first = worker.run_once()
    assert first["results"][0]["status"] == "pending"
    assert first["results"][0]["attempts"] == 1
    assert "retry-secret" not in str(first)
    now[0] = 115.0
    second = worker.run_once()
    assert second["results"][0]["status"] == "delivered"
    assert second["delivery_semantics"] == "at_least_once"
    failed_ids = {row["id"] for row in log.list_events(delivery_status="failed", limit=20)}
    assert original["id"] in failed_ids
    operations = log.list_retry_operations(original["id"])
    assert len(operations) == 2
    assert operations[1]["status"] == "failed"
    assert operations[1]["retry_event_id"] is not None


def test_retry_worker_claim_is_exclusive_and_expired_lease_is_reclaimed(tmp_path):
    now = [200.0]
    calls = []
    log = SQLiteAlertAuditLog(tmp_path / "alerts.sqlite3", notifier=calls.append, clock=lambda: now[0])
    # Create a failed event without depending on notifier delivery.
    event = _event()
    event_id = log(event)["event_id"]
    with log._connect() as db:
        db.execute("UPDATE alert_audit_events SET delivery_status='failed' WHERE id=?", (event_id,))
    log.schedule_retry(event_id, initial_delay_seconds=1)
    now[0] = 201.0
    first = log.claim_due_retries(lease_seconds=5)
    assert len(first) == 1
    assert log.claim_due_retries(lease_seconds=5) == []
    now[0] = 206.0
    reclaimed = log.claim_due_retries(lease_seconds=5)
    assert len(reclaimed) == 1
    assert reclaimed[0]["event_id"] == event_id


def test_retry_schedule_rejects_nonfailed_and_invalid_limits(tmp_path):
    log = SQLiteAlertAuditLog(tmp_path / "alerts.sqlite3", notifier=lambda payload: None)
    event_id = log(_event())["event_id"]
    with pytest.raises(AlertAuditError, match="仅允许安排failed"):
        log.schedule_retry(event_id)
    with pytest.raises(AlertAuditError, match="max_attempts"):
        log.schedule_retry(event_id, max_attempts=0)
