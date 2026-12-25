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
        if len(calls)==1: raise RuntimeError("temporary notification failure")
    log=SQLiteAlertAuditLog(tmp_path/"alerts.sqlite3",notifier=notifier,clock=lambda:100.0)
    with pytest.raises(RuntimeError,match="temporary"): log(event())
    failed=log.list_events(delivery_status="failed")
    assert len(failed)==1 and "temporary notification failure" in failed[0]["delivery_error"]
    assert log(event())["status"]=="delivered"
    assert len(log.list_events())==2


def test_retention_and_filters_are_bounded(tmp_path):
    log=SQLiteAlertAuditLog(tmp_path/"alerts.sqlite3",max_rows=2,clock=lambda:100.0)
    log(event("one")); log(event("two")); log(event("three"))
    assert len(log.list_events(limit=10))==2
    assert log.list_events(category="other")==[]
    assert log.status()["total_events"]==2


def test_invalid_payload_and_query_are_rejected(tmp_path):
    log=SQLiteAlertAuditLog(tmp_path/"alerts.sqlite3")
    bad=event(); bad["fingerprint"]="bad"
    with pytest.raises(AlertAuditError,match="fingerprint"): log(bad)
    with pytest.raises(AlertAuditError,match="limit"): log.list_events(limit=0)
    with pytest.raises(AlertAuditError,match="delivery_status"): log.list_events(delivery_status=[])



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

    retried = log.retry_failed(original["id"])

    assert retried["status"] == "retried"
    assert retried["original_event_id"] == original["id"]
    assert retried["retry_event_id"] != original["id"]
    rows = log.list_events()
    assert len(rows) == 2
    assert {row["delivery_status"] for row in rows} == {"failed", "delivered"}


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
