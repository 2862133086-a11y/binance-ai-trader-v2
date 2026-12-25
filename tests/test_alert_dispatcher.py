import pytest

from backend.market_data.alert_dispatcher import AlertDispatchError, MarketAlertDispatcher


def test_dispatch_sends_once_and_suppresses_duplicate_within_cooldown():
    sent = []
    now = [10.0]
    dispatcher = MarketAlertDispatcher(sent.append, cooldown_seconds=30, clock=lambda: now[0])
    event = {"category": "stale_market_data", "symbol": "BTCUSDT", "message": "quote stale"}
    first = dispatcher.dispatch(event)
    second = dispatcher.dispatch(event)
    assert first["status"] == "sent"
    assert second["status"] == "suppressed"
    assert len(sent) == 1
    now[0] = 40.0
    assert dispatcher.dispatch(event)["status"] == "sent"
    assert len(sent) == 2


def test_sink_failure_does_not_mark_alert_as_sent():
    calls = []

    def sink(payload):
        calls.append(payload)
        if len(calls) == 1:
            raise RuntimeError("temporary sink failure")

    dispatcher = MarketAlertDispatcher(sink, cooldown_seconds=60, clock=lambda: 1.0)
    event = {"category": "feed_gap", "message": "feed gap"}
    with pytest.raises(RuntimeError):
        dispatcher.dispatch(event)
    assert dispatcher.dispatch(event)["status"] == "sent"
    assert len(calls) == 2


def test_invalid_event_and_non_finite_details_are_rejected():
    dispatcher = MarketAlertDispatcher(lambda _: None)
    with pytest.raises(AlertDispatchError):
        dispatcher.dispatch({"category": "x", "message": "bad", "details": {"x": float("nan")}})
    with pytest.raises(AlertDispatchError):
        dispatcher.dispatch({"category": "x", "symbol": "btcusdt", "message": "bad"})


def test_state_is_bounded_and_clearable():
    dispatcher = MarketAlertDispatcher(lambda _: None, cooldown_seconds=0, max_entries=2, clock=lambda: 1.0)
    for index in range(4):
        dispatcher.dispatch({"category": "test", "message": f"event-{index}"})
    assert dispatcher.status()["tracked_fingerprints"] <= 2
    dispatcher.clear()
    assert dispatcher.status()["tracked_fingerprints"] == 0


def test_severity_and_payload_size_are_validated():
    dispatcher = MarketAlertDispatcher(lambda _: None)
    with pytest.raises(AlertDispatchError):
        dispatcher.dispatch({"category": "x", "severity": "fatal", "message": "bad"})
    with pytest.raises(AlertDispatchError):
        dispatcher.dispatch({"category": "x", "message": "bad", "details": {"blob": "x" * 5000}})


def test_unhashable_severity_is_rejected_cleanly():
    dispatcher = MarketAlertDispatcher(lambda _: None)
    with pytest.raises(AlertDispatchError, match="severity"):
        dispatcher.dispatch({"category": "x", "severity": [], "message": "bad"})
