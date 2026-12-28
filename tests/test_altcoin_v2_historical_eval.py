import json
from datetime import datetime, timezone

import pytest

from backend.strategy.altcoin_v2_historical_eval import (
    evaluate_observations,
    load_observations,
)


def _record(scanned_at, symbol="AAAUSDT", price=100, score=25, direction="up",
            underlying_type="COIN", status="success"):
    return {
        "scanned_at": scanned_at,
        "result": {
            "status": "success",
            "results": [{
                "symbol": symbol,
                "underlying_type": underlying_type,
                "status": status,
                "market_context": {"last_price": price},
                "anomaly_v2": {
                    "status": "success",
                    "model_version": 2,
                    "anomaly_score": score,
                    "direction": direction,
                },
            }],
        },
    }


def _iso(minutes):
    value = datetime(2026, 1, 1, tzinfo=timezone.utc)
    from datetime import timedelta
    return (value + timedelta(minutes=minutes)).isoformat()


def test_load_history_accepts_only_successful_coin_v2_observations(tmp_path):
    path = tmp_path / "history.jsonl"
    rows = [
        _record(_iso(0)),
        _record(_iso(5), price=105),
        _record(_iso(10), underlying_type="USDT"),
        _record(_iso(15), status="error"),
    ]
    path.write_text(
        "".join(json.dumps(row) + "\n" for row in rows),
        encoding="utf-8",
    )
    by_symbol, stats = load_observations([path])
    assert len(by_symbol["AAAUSDT"]) == 2
    assert stats["unique_observations"] == 2
    assert stats["records_read"] == 4


def test_evaluator_matches_only_observations_at_or_after_horizon():
    by_symbol = {
        "AAAUSDT": [
            {"symbol": "AAAUSDT", "timestamp_ms": 1000000, "price": 100,
             "score": 45, "direction": "up"},
            {"symbol": "AAAUSDT", "timestamp_ms": 1300000, "price": 102,
             "score": 20, "direction": "down"},
            {"symbol": "AAAUSDT", "timestamp_ms": 1600000, "price": 99,
             "score": 10, "direction": "neutral"},
            {"symbol": "AAAUSDT", "timestamp_ms": 1900000, "price": 101,
             "score": 15, "direction": "up"},
        ]
    }
    report = evaluate_observations(by_symbol, max_lateness_seconds=0)
    five = report["horizons"]["5m"]
    assert five["sample_count"] == 3
    assert five["mean_forward_return_percent"] is not None
    # The second observation's 5m label is the third observation, not a
    # pre-target observation; its return is measured from 102 to 99.
    assert five["mean_direction_adjusted_return_percent"] is not None
    assert report["trading_enabled"] is False
    assert report["research_only"] is True


def test_evaluator_excludes_future_observation_outside_lateness_window():
    by_symbol = {
        "AAAUSDT": [
            {"symbol": "AAAUSDT", "timestamp_ms": 1000000, "price": 100,
             "score": 45, "direction": "up"},
            {"symbol": "AAAUSDT", "timestamp_ms": 1000000 + 600000, "price": 110,
             "score": 20, "direction": "up"},
        ]
    }
    report = evaluate_observations(by_symbol, max_lateness_seconds=60)
    assert report["horizons"]["5m"]["sample_count"] == 0
    assert report["horizons"]["5m"]["unmatched_entries"] == 2


def test_evaluator_rejects_invalid_lateness():
    with pytest.raises(ValueError):
        evaluate_observations({}, max_lateness_seconds=3601)
