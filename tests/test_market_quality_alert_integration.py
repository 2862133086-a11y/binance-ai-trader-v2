import pytest

from backend.market_data.alert_dispatcher import MarketAlertDispatcher
from backend.market_data.market_data_quality import dispatch_market_data_quality_alerts


def test_quality_report_alerts_are_dispatched_and_cooled_down():
    sent = []
    dispatcher = MarketAlertDispatcher(sent.append, cooldown_seconds=60, clock=lambda: 10.0)
    report = {
        "status": "error",
        "symbol": "BTCUSDT",
        "alerts": [
            {
                "severity": "error",
                "code": "KLINE_GAPS",
                "market": "spot",
                "count": 2,
                "message": "spot klines contain gaps",
            },
            {
                "severity": "warning",
                "code": "BORROW_RATE_STALE",
                "message": "borrow rate snapshot is stale",
            },
        ],
    }

    first = dispatch_market_data_quality_alerts(report, dispatcher)
    second = dispatch_market_data_quality_alerts(report, dispatcher)

    assert [item["status"] for item in first] == ["sent", "sent"]
    assert [item["status"] for item in second] == ["suppressed", "suppressed"]
    assert len(sent) == 2
    assert sent[0]["severity"] == "critical"
    assert sent[0]["category"] == "KLINE_GAPS"
    assert sent[0]["symbol"] == "BTCUSDT"
    assert sent[0]["details"] == {"market": "spot", "count": 2}
    assert sent[1]["severity"] == "warning"


def test_quality_report_with_no_alerts_sends_nothing():
    sent = []
    dispatcher = MarketAlertDispatcher(sent.append)
    assert dispatch_market_data_quality_alerts(
        {"status": "healthy", "symbol": "ETHUSDT", "alerts": []},
        dispatcher,
    ) == []
    assert sent == []


@pytest.mark.parametrize(
    "report",
    [
        None,
        {},
        {"alerts": "not-a-list"},
        {"symbol": "btcusdt", "alerts": []},
        {"symbol": "BTCUSDT", "alerts": [{"severity": "fatal", "code": "BAD"}]},
        {"symbol": "BTCUSDT", "alerts": [{"severity": "warning"}]},
    ],
)
def test_invalid_quality_report_alerts_are_rejected(report):
    dispatcher = MarketAlertDispatcher(lambda _: None)
    with pytest.raises(ValueError):
        dispatch_market_data_quality_alerts(report, dispatcher)


def test_quality_report_alerts_require_a_dispatcher():
    with pytest.raises(ValueError, match="dispatch"):
        dispatch_market_data_quality_alerts(
            {"symbol": "BTCUSDT", "alerts": []},
            object(),
        )
