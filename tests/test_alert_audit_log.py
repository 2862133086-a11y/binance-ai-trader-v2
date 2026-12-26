import pytest
from backend.market_data.alert_audit_log import AlertAuditError, SQLiteAlertAuditLog


def event(message="risk limit reached"):
    return {"category":"account_risk","severity":"critical","symbol":"BTCUSDT",
            "message":message,"details":{"balance":180.0},"fingerprint":"a"*64}


def test_persists_and_reads_after_reopen(tmp_path):
    path=tmp_path/"audit"/"alerts.sqlite3"
    assert SQLiteAlertAuditLog(path,clock=lambda:100.0)(event())["status"]=="recorded"
    log=SQLiteAlertAuditLog(path,clock=lambda:101.0)
    rows=log.list_events()
    assert len(rows)==1 and rows[0]["delivery_status"]=="recorded"
    assert rows[0]["payload"]["details"]["balance"]==180.0
    assert log.status()["total_events"]==1


def test_alert_payload_redacts_nested_credentials_before_storage_and_delivery(tmp_path):
    delivered = []
    log = SQLiteAlertAuditLog(
        tmp_path / "alerts.sqlite3",
        notifier=delivered.append,
    )
    payload = event("authorization: Bearer abcdefghijklmnopqrstuvwxyz012345")
    payload["details"] = {
        "api_key": "private-api-key-value",
        "nested": {"refresh_token": "private-refresh-token-value"},
    }

    log(payload)
    stored = log.list_events()[0]

    assert stored["message"] == "authorization: Bearer [REDACTED]"
    assert stored["payload"]["details"]["api_key"] == "[REDACTED]"
    assert stored["payload"]["details"]["nested"]["refresh_token"] == "[REDACTED]"
    assert delivered[0]["details"]["api_key"] == "[REDACTED]"
    assert "private-api-key-value" not in repr(stored)
    assert "private-refresh-token-value" not in repr(delivered)


def test_successful_notification_is_recorded(tmp_path):
    sent=[]
    log=SQLiteAlertAuditLog(tmp_path/"alerts.sqlite3",notifier=sent.append,clock=lambda:100.0)
    assert log(event())["status"]=="delivered"
    assert len(sent)==1
    assert log.list_events(delivery_status="delivered")[0]["delivery_status"]=="delivered"


def test_failed_notification_is_audited_and_retryable(tmp_path):
    calls=[]
    def notifier(payload):
        calls.append(payload)
        if len(calls) == 1:
            raise RuntimeError("temporary notification failure")
    log = SQLiteAlertAuditLog(tmp_path / "alerts.sqlite3", notifier=notifier, clock=lambda: 100.0)
    with pytest.raises(RuntimeError, match="temporary"):
        log(event())
    failed=log.list_events(delivery_status="failed")
    assert len(failed)==1 and "temporary notification failure" in failed[0]["delivery_error"]
    assert log(event())["status"]=="delivered"
    assert len(log.list_events())==2


def test_retention_and_filters_are_bounded(tmp_path):
    log = SQLiteAlertAuditLog(tmp_path / "alerts.sqlite3", max_rows=2, clock=lambda: 100.0)
    log(event("one"))
    log(event("two"))
    log(event("three"))
    assert len(log.list_events(limit=10))==2
    assert log.list_events(category="other")==[]
    assert log.status()["total_events"]==2


def test_invalid_payload_and_query_are_rejected(tmp_path):
    log = SQLiteAlertAuditLog(tmp_path / "alerts.sqlite3")
    bad = event()
    bad["fingerprint"] = "bad"
    with pytest.raises(AlertAuditError, match="fingerprint"):
        log(bad)
    with pytest.raises(AlertAuditError, match="limit"):
        log.list_events(limit=0)
    with pytest.raises(AlertAuditError, match="delivery_status"):
        log.list_events(delivery_status=[])



def test_explicit_retry_creates_new_attempt_and_preserves_original_failure(tmp_path):
    calls = []
    def notifier(payload):
        calls.append(payload)
        if len(calls) == 1:
            raise RuntimeError("temporary outage")

    log = SQLiteAlertAuditLog(
        tmp_path / "alerts.sqlite3",
        notifier=notifier,
        clock=lambda: 100.0,
    )
    with pytest.raises(RuntimeError, match="temporary outage"):
        log(event())
    original = log.list_events(delivery_status="failed")[0]

    retried = log.retry_failed(original["id"], actor="risk-operator")

    assert retried["status"] == "retried"
    assert retried["original_event_id"] == original["id"]
    assert retried["retry_event_id"] != original["id"]
    assert retried["actor"] == "risk-operator"
    operations = log.list_retry_operations(original["id"])
    assert operations[0]["actor"] == "risk-operator"
    assert operations[0]["status"] == "delivered"
    assert operations[0]["retry_event_id"] == retried["retry_event_id"]
    rows = log.list_events()
    assert len(rows) == 2
    assert {row["delivery_status"] for row in rows} == {"failed", "delivered"}


def test_explicit_retry_rejects_duplicate_after_success(tmp_path):
    calls = []

    def notifier(payload):
        calls.append(payload)
        if len(calls) == 1:
            raise RuntimeError("temporary outage")

    log = SQLiteAlertAuditLog(
        tmp_path / "alerts.sqlite3",
        notifier=notifier,
    )
    with pytest.raises(RuntimeError, match="temporary outage"):
        log(event())
    original = log.list_events(delivery_status="failed")[0]

    log.retry_failed(original["id"], actor="risk-operator")
    with pytest.raises(AlertAuditError, match="已成功重试"):
        log.retry_failed(original["id"], actor="risk-operator")
    assert len(calls) == 2


def test_explicit_retry_without_actor_is_still_audited_and_deduplicated(tmp_path):
    calls = []

    def notifier(payload):
        calls.append(payload)
        if len(calls) == 1:
            raise RuntimeError("temporary outage")

    log = SQLiteAlertAuditLog(tmp_path / "alerts.sqlite3", notifier=notifier)
    with pytest.raises(RuntimeError, match="temporary outage"):
        log(event())
    original = log.list_events(delivery_status="failed")[0]

    log.retry_failed(original["id"])
    with pytest.raises(AlertAuditError, match="已成功重试"):
        log.retry_failed(original["id"])
    operations = log.list_retry_operations(original["id"])
    assert len(operations) == 1
    assert operations[0]["actor"] == "system"
    assert operations[0]["status"] == "delivered"
    assert len(calls) == 2


def test_explicit_retry_rejects_unknown_nonfailed_and_missing_notifier(tmp_path):
    no_notifier = SQLiteAlertAuditLog(tmp_path / "no-notifier.sqlite3")
    recorded = no_notifier(event())
    with pytest.raises(AlertAuditError, match="未配置notifier"):
        no_notifier.retry_failed(recorded["event_id"])
    sent = SQLiteAlertAuditLog(
        tmp_path / "sent.sqlite3",
        notifier=lambda payload: None,
    )
    delivered = sent(event())
    with pytest.raises(AlertAuditError, match="仅允许重试failed"):
        sent.retry_failed(delivered["event_id"])
    with pytest.raises(AlertAuditError, match="不存在"):
        sent.retry_failed(999999)



def test_alert_review_acknowledgement_and_resolution_are_append_only(tmp_path):
    log = SQLiteAlertAuditLog(tmp_path / "alerts.sqlite3", clock=lambda: 200.0)
    event_id = log(event())["event_id"]

    assert log.review_status(event_id) == "unreviewed"
    ack = log.acknowledge(event_id, actor="ops.user", note="Investigating risk event")
    assert ack["action"] == "acknowledged"
    assert log.review_status(event_id) == "acknowledged"
    resolved = log.resolve(event_id, actor="ops.user", note="Checked paper account and orders")
    assert resolved["action"] == "resolved"
    assert log.review_status(event_id) == "resolved"
    assert [item["action"] for item in log.list_reviews(event_id)] == [
        "resolved", "acknowledged",
    ]


def test_alert_review_requires_valid_state_actor_and_event(tmp_path):
    log = SQLiteAlertAuditLog(tmp_path / "alerts.sqlite3")
    event_id = log(event())["event_id"]
    with pytest.raises(AlertAuditError, match="先确认"):
        log.resolve(event_id, actor="operator", note="not yet acknowledged")
    log.acknowledge(event_id, actor="operator")
    with pytest.raises(AlertAuditError, match="不能重复确认"):
        log.acknowledge(event_id, actor="operator")
    log.resolve(event_id, actor="operator", note="done")
    with pytest.raises(AlertAuditError, match="不能重复确认"):
        log.acknowledge(event_id, actor="operator")
    with pytest.raises(AlertAuditError, match="actor"):
        log.acknowledge(event_id + 100, actor="bad actor")
    with pytest.raises(AlertAuditError, match="不存在"):
        log.review_status(999999)


def test_alert_review_persists_across_reopen_and_is_removed_with_retention(tmp_path):
    path = tmp_path / "alerts.sqlite3"
    log = SQLiteAlertAuditLog(path, max_rows=1)
    first = log(event("first"))["event_id"]
    log.acknowledge(first, actor="operator", note="seen")
    reopened = SQLiteAlertAuditLog(path, max_rows=1)
    assert reopened.review_status(first) == "acknowledged"
    second = reopened(event("second"))["event_id"]
    assert reopened.review_status(second) == "unreviewed"
    assert reopened.list_reviews(first) == []


def test_notifier_exception_is_redacted_and_retry_event_is_linked(tmp_path):
    def notifier(payload):
        raise RuntimeError("provider error api_secret=very-secret-token")
    log = SQLiteAlertAuditLog(tmp_path / "alerts.sqlite3", notifier=notifier)
    with pytest.raises(RuntimeError, match="provider error"):
        log(event())
    original = log.list_events(delivery_status="failed")[0]
    assert "very-secret-token" not in original["delivery_error"]
    scheduled = log.schedule_retry(original["id"], initial_delay_seconds=1)
    assert scheduled["status"] == "pending"
    with pytest.raises(RuntimeError):
        log.retry_failed(original["id"], actor="alert-worker")
    operations = log.list_retry_operations(original["id"])
    assert operations[0]["status"] == "failed"
    assert operations[0]["retry_event_id"] is not None
    retry = next(
        row for row in log.list_events(limit=20)
        if row["id"] == operations[0]["retry_event_id"]
    )
    assert "very-secret-token" not in retry["delivery_error"]
