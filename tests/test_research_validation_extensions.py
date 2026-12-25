import pytest

from backend.backtest.pattern_oos_validation import evaluate_pattern_walk_forward
from backend.market_data.research_event_sources import (\n    normalize_official_event, to_market_event_filter_payload,\n)
from backend.backtest.independent_flow_research import evaluate_feature_forward_returns


def test_pattern_oos_uses_later_chronological_folds_and_never_enables_execution():
    rows = []
    for i in range(80):
        candidate = i % 2 == 0
        rows.append({
            "timestamp_ms": i + 1, "candidate": candidate,
            "actual_positive": candidate, "false_breakout": False,
            "realized_r": 1.2 if candidate else None, "regime": "trend",
        })
    result = evaluate_pattern_walk_forward(
        rows, pattern="bull_flag", min_train=20, test_size=15, embargo_bars=1
    )
    assert result["fold_count"] >= 2
    assert result["metrics"]["precision"] == 1.0
    assert result["metrics"]["recall"] == 1.0
    assert result["execution_enabled"] is False
    assert result["standalone_entry_enabled"] is False


def test_pattern_oos_rejects_unsorted_timestamps():
    with pytest.raises(ValueError):
        evaluate_pattern_walk_forward([
            {"timestamp_ms": 2, "candidate": False, "actual_positive": False, "regime": "range"},
            {"timestamp_ms": 1, "candidate": False, "actual_positive": False, "regime": "range"},
        ], pattern="bull_flag", min_train=20)


def test_official_event_source_checks_domain_and_calibrates_window():
    event = normalize_official_event("federal_reserve", {
        "title": "FOMC decision", "event_type": "macro",
        "event_time_ms": 10_000_000, "published_at_ms": 9_000_000,
        "url": "https://www.federalreserve.gov/newsevents.htm",
    })
    assert event["source_trust"] == 1.0
    assert event["impact_start_ms"] == 6_400_000
    assert event["impact_end_ms"] == 17_200_000
    assert event["requires_human_review"] is True\n    risk_event = to_market_event_filter_payload(event)\n    assert risk_event["severity"] == "medium"\n    assert risk_event["event_type"] == "macro"


def test_official_event_rejects_domain_spoofing():
    with pytest.raises(ValueError):
        normalize_official_event("bls", {
            "title": "CPI", "event_type": "macro",
            "event_time_ms": 10_000, "published_at_ms": 9_000,
            "url": "https://bls.gov.attacker.example/data",
        })


def test_independent_feature_research_is_non_executable():
    rows = [{"timestamp_ms": i + 1, "feature_value": float(i % 2),
             "forward_return": float(i % 2) / 1000} for i in range(40)]
    result = evaluate_feature_forward_returns(
        rows, feature="aggressive_buy_imbalance", horizon_ms=60_000
    )
    assert result["execution_enabled"] is False
    assert result["sample_count"] == 40
    assert result["fold_count"] >= 1
    assert result["predictive_validity"].startswith("not_established")
