import json
import os
from datetime import datetime, timezone

import pytest

from backend.strategy.altcoin_monitor import run_monitor
from backend.strategy.altcoin_scanner import AltcoinAnomalyScanner
from backend.strategy.altcoin_public_snapshot import (
    build_public_snapshot,
    write_public_snapshot,
)


def sample_record():
    return {
        "scanned_at": datetime.now(timezone.utc).isoformat(),
        "iteration": 7,
        "result": {
            "status": "partial",
            "scanned": 2,
            "candidate_count": 25,
            "error_count": 1,
            "leverage_context_error_count": 1,
            "account_balance": 200,
            "api_key": "must-not-leak",
            "results": [
                {
                    "symbol": "ETHUSDT",
                    "status": "success",
                    "stage": "early_watch",
                    "anomaly_score": 12.5,
                    "alert": True,
                    "early_move_detected": True,
                    "pump_detected": False,
                    "exhaustion_signal": False,
                    "reversal_confirmed": False,
                    "market_context": {
                        "last_price": 2500.5,
                        "price_change_percent": 2.3,
                        "quote_volume": 100000000,
                        "contract_status": "TRADING",
                        "underlying_type": "COIN",
                    },
                    "leverage_context": {
                        "funding_rate": 0.01,
                        "open_interest_change_percent": 99,
                    },
                    "warning": "private or untrusted free text",
                },
                {
                    "symbol": "../bad",
                    "status": "success",
                    "stage": "normal",
                    "alert": True,
                },
            ],
            "internal_traceback": "must-not-leak",
        },
    }


def test_public_snapshot_uses_strict_allowlist_and_safe_flags():
    snapshot = build_public_snapshot(sample_record())

    assert snapshot["schema_version"] == 2
    assert snapshot["status"] == "partial"
    assert snapshot["scanned"] == 2
    assert snapshot["alert_count"] == 1
    assert snapshot["research_only"] is True
    assert snapshot["trading_enabled"] is False
    assert len(snapshot["results"]) == 1
    item = snapshot["results"][0]
    assert item["symbol"] == "ETHUSDT"
    assert item["market"]["last_price"] == 2500.5
    encoded = json.dumps(snapshot, ensure_ascii=False)
    for forbidden in (
        "api_key",
        "must-not-leak",
        "account_balance",
        "funding_rate",
        "open_interest_change_percent",
        "internal_traceback",
        "contract_status",
        "warning",
    ):
        assert forbidden not in encoded


@pytest.mark.parametrize("symbol", ["USDT", "BTC", "btcusdt", "BTCUSDC", "../USDT"])
def test_public_snapshot_rejects_invalid_usdt_symbols(symbol):
    record = sample_record()
    record["result"]["results"][0]["symbol"] = symbol
    snapshot = build_public_snapshot(record)
    assert snapshot["results"] == []


def test_public_snapshot_rejects_invalid_timestamp():
    record = sample_record()
    record["scanned_at"] = "not-a-time"
    with pytest.raises(ValueError):
        build_public_snapshot(record)


def test_public_snapshot_sanitizes_non_finite_numbers():
    record = sample_record()
    record["result"]["results"][0]["anomaly_score"] = float("nan")
    snapshot = build_public_snapshot(record)
    assert snapshot["results"][0]["anomaly_score"] is None


def test_public_snapshot_is_atomic_json_with_public_read_mode(tmp_path):
    target = tmp_path / "research" / "snapshot.json"
    write_public_snapshot(sample_record(), target)

    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["trading_enabled"] is False
    assert target.stat().st_mode & 0o777 == 0o644
    assert not list(target.parent.glob("*.tmp"))
    assert not list(target.parent.glob(".*.tmp"))


def test_monitor_writes_separate_public_snapshot(tmp_path):
    scanner = AltcoinAnomalyScanner(ticker_source=lambda: {"status": "success", "data": []})
    scanner.scan_market = lambda **kwargs: sample_record()["result"]
    private_log = tmp_path / "private.jsonl"
    public_file = tmp_path / "public" / "snapshot.json"

    result = run_monitor(
        scanner=scanner,
        interval_seconds=60,
        max_iterations=1,
        output_path=private_log,
        public_output_path=public_file,
    )

    private_record = json.loads(private_log.read_text(encoding="utf-8").splitlines()[0])
    public_record = json.loads(public_file.read_text(encoding="utf-8"))
    assert result["iterations"] == 1
    assert result["trading_enabled"] is False
    assert private_record["result"]["account_balance"] == 200
    assert "account_balance" not in json.dumps(public_record)


def test_monitor_rejects_same_private_and_public_path(tmp_path):
    target = tmp_path / "same.json"
    scanner = AltcoinAnomalyScanner(ticker_source=lambda: {"status": "success", "data": []})
    with pytest.raises(ValueError, match="必须使用不同文件"):
        run_monitor(
            scanner=scanner,
            output_path=target,
            public_output_path=target,
        )


@pytest.mark.parametrize("malformed", [[], {}, None])
def test_public_snapshot_handles_malformed_status_values(malformed):
    record = sample_record()
    record["result"]["status"] = malformed
    record["result"]["results"][0]["status"] = malformed
    snapshot = build_public_snapshot(record)
    assert snapshot["status"] == "error"
    assert snapshot["results"][0]["status"] == "error"


def test_public_snapshot_ranks_all_valid_results_before_twenty_item_cap():
    record = sample_record()
    invalid_prefix = [
        {"symbol": "../invalid", "status": "success", "anomaly_score": 1000}
        for _ in range(5)
    ]
    valid_results = [
        {
            "symbol": f"COIN{index:02d}USDT",
            "status": "success",
            "stage": "normal",
            "anomaly_score": float(index),
            "market_context": {"underlying_type": "COIN"},
        }
        for index in range(25)
    ]
    record["result"]["results"] = invalid_prefix + valid_results

    snapshot = build_public_snapshot(record)

    assert len(snapshot["results"]) == 20
    assert [item["anomaly_score"] for item in snapshot["results"]] == [
        float(index) for index in range(24, 4, -1)
    ]
    assert snapshot["results"][0]["symbol"] == "COIN24USDT"
    assert snapshot["results"][-1]["symbol"] == "COIN05USDT"


def test_public_snapshot_places_missing_scores_after_scored_results():
    record = sample_record()
    record["result"]["results"] = [
        {
            "symbol": "ZZZUSDT",
            "status": "success",
            "anomaly_score": None,
            "market_context": {"underlying_type": "COIN"},
        },
        {
            "symbol": "BBB USDT".replace(" ", ""),
            "status": "success",
            "anomaly_score": 8,
            "market_context": {"underlying_type": "COIN"},
        },
        {
            "symbol": "AAAUSDT",
            "status": "success",
            "anomaly_score": 8,
            "market_context": {"underlying_type": "COIN"},
        },
    ]

    snapshot = build_public_snapshot(record)

    assert [item["symbol"] for item in snapshot["results"]] == [
        "AAAUSDT",
        "BBB USDT".replace(" ", ""),
        "ZZZUSDT",
    ]


def test_public_snapshot_includes_aggregate_v2_diagnostics_before_top20_cap():
    record = sample_record()
    record["result"]["results"] = []
    for index in range(25):
        record["result"]["results"].append({
            "symbol": f"COIN{index:02d}USDT",
            "status": "success",
            "anomaly_score": 90 - index,
            "market_context": {"underlying_type": "COIN"},
            "anomaly_v2": {
                "status": "success" if index < 23 else "incomplete",
                "anomaly_score": 90 - index if index < 23 else None,
                "overall_grade": "A" if index < 10 else ("B" if index < 23 else None),
                "data_quality_grade": "A" if index < 20 else "C",
                "ranking_eligible": index < 18,
                "missing_metrics": [] if index < 23 else ["three_day_quote_volume_ratio"],
                "factor_metrics": {"three_day_quote_volume_ratio": 2.0} if index < 23 else {},
            },
            # The quote-volume source can be complete even when a different
            # critical metric prevents V2.2 from returning factor_metrics.
            "three_day_quote_volume": {
                "status": "success" if index < 24 else "incomplete",
                "ratio": 2.0 if index < 24 else None,
            },
        })
    snapshot = build_public_snapshot(record)
    diagnostics = snapshot["diagnostics"]
    assert len(snapshot["results"]) == 20
    assert diagnostics["source_result_count"] == 25
    assert diagnostics["v2_result_count"] == 25
    assert diagnostics["scored_count"] == 23
    assert diagnostics["ranking_eligible_count"] == 18
    assert diagnostics["status_counts"] == {
        "success": 23, "incomplete": 2, "stale_data": 0, "invalid_data": 0, "other": 0,
    }
    assert diagnostics["three_day_quote_volume_status_counts"] == {
        "success": 24, "incomplete": 1, "missing": 0,
    }


def test_public_snapshot_includes_aggregate_score_component_diagnostics_without_symbols():
    record = sample_record()
    record["result"]["results"] = [
        {
            "symbol": "ALPHAUSDT", "status": "success", "alert": True,
            "market_context": {"underlying_type": "COIN"},
            "anomaly_v2": {
                "status": "success", "raw_score": 58.0, "final_score": 58.0,
                "direction": "up",
                "score_components": {
                    "volume_anomaly": 7, "price_relative_strength": 5,
                    "open_interest_change": 6, "taker_flow": 6.5,
                    "order_book_depth_spread": 5, "volatility_breakout": 6,
                    "ma_deviation": 5, "three_day_quote_volume_expansion": 17,
                    "private_field": "must-not-leak",
                },
            },
        },
        {
            "symbol": "BETAUSDT", "status": "success", "alert": False,
            "market_context": {"underlying_type": "COIN"},
            "anomaly_v2": {
                "status": "success", "raw_score": 42.0, "final_score": 42.0,
                "direction": "down",
                "score_components": {
                    "volume_anomaly": 0, "price_relative_strength": 2,
                    "open_interest_change": 3, "taker_flow": 0,
                    "order_book_depth_spread": 1, "volatility_breakout": 0,
                    "ma_deviation": 2, "three_day_quote_volume_expansion": 10,
                },
            },
        },
    ]
    snapshot = build_public_snapshot(record)
    diagnostics = snapshot["diagnostics"]
    assert diagnostics["raw_score_distribution"]["count"] == 2
    assert diagnostics["raw_score_distribution"]["mean"] == 50
    assert diagnostics["raw_score_distribution"]["buckets"]["40_59"] == 2
    assert diagnostics["final_score_distribution"]["min"] == 42
    assert diagnostics["score_component_stats"]["volume_anomaly"] == {
        "weight": 14.0, "count": 2, "mean": 3.5,
        "mean_percent_of_weight": 25.0, "min": 0.0, "max": 7.0,
        "zero_score_count": 1, "full_score_count": 0,
    }
    assert diagnostics["direction_counts"] == {
        "up": 1, "down": 1, "neutral": 0, "unknown": 0,
    }
    assert diagnostics["full_scan_alert_count"] == 1
    encoded = json.dumps(diagnostics, ensure_ascii=False)
    assert "ALPHAUSDT" not in encoded
    assert "BETAUSDT" not in encoded
    assert "private_field" not in encoded
    assert "must-not-leak" not in encoded


def test_public_snapshot_exposes_only_allowlisted_v2_score_and_liquidity():
    record = sample_record()
    record["result"]["results"][0].update({
        "anomaly_v2": {
            "status": "success",
            "model_version": "2.2",
            "anomaly_score": 87.5,
            "raw_score": 90.5,
            "final_score": 87.5,
            "overall_grade": "A",
            "data_quality_deduction": 3,
            "data_quality_grade": "B",
            "ranking_eligible": True,
            "data_quality_issues": ["noncritical_metric_incomplete"],
            "direction": "down",
            "score_components": {
                "volume_anomaly": 12,
                "price_relative_strength": 8,
                "open_interest_change": 10,
                "taker_flow": 11,
                "order_book_depth_spread": 7,
                "volatility_breakout": 9,
                "ma_deviation": 10,
                "three_day_quote_volume_expansion": 19,
                "private_field": "must-not-leak",
            },
            "factor_metrics": {
                "ma20_deviation_percent": 0.4,
                "ma50_deviation_percent": 0.8,
                "three_day_quote_volume_ratio": 2.2,
                "private_field": "must-not-leak",
            },
            "direction_method": "ma20_slope_over_1h_using_closed_5m_bars",
            "source_timestamps_ms": {"private_field": 1},
        },
        "order_book_context": {
            "status": "success",
            "liquidity_quality": "poor",
            "metrics": {
                "current_spread_bps": 32.5,
                "current_depth_usdt": 12000,
                "order_book_depth_change_percent": -55,
                "spread_change_percent": 90,
                "book_imbalance": -0.4,
                "private_field": "must-not-leak",
            },
        },
    })
    snapshot = build_public_snapshot(record)
    item = snapshot["results"][0]

    assert item["anomaly_v2"]["anomaly_score"] == 87.5
    assert item["anomaly_v2"]["raw_score"] == 90.5
    assert item["anomaly_v2"]["data_quality_deduction"] == 3
    assert item["anomaly_v2"]["data_quality_grade"] == "B"
    assert item["anomaly_v2"]["ranking_eligible"] is True
    assert item["anomaly_v2"]["direction"] == "down"
    assert item["anomaly_v2"]["model_version"] == "2.2"
    assert item["anomaly_v2"]["factor_metrics"]["ma20_deviation_percent"] == 0.4
    assert "private_field" not in json.dumps(item["anomaly_v2"], ensure_ascii=False)
    assert item["liquidity"]["quality"] == "poor"
    assert item["liquidity"]["spread_bps"] == 32.5
    encoded = json.dumps(snapshot, ensure_ascii=False)
    assert "private_field" not in encoded
    assert "must-not-leak" not in encoded
    assert "funding_rate" not in encoded


def test_public_snapshot_exposes_only_bounded_liquidity_impact_fields():
    record = sample_record()
    record["result"]["results"][0]["liquidity_impact"] = {
        "status": "success",
        "quality": "good",
        "snapshot_age_ms": 1200,
        "impact_by_notional": [{
            "notional_usdt": 500,
            "buy": {
                "complete": True, "slippage_bps": 8.2,
                "filled_quote_usdt": 500, "unfilled_quote_usdt": 0,
                "private_field": "must-not-leak",
            },
            "sell": {
                "complete": False, "slippage_bps": None,
                "filled_quote_usdt": 300, "unfilled_quote_usdt": 200,
            },
            "raw_order_book": "must-not-leak",
        }],
        "api_key": "must-not-leak",
    }
    snapshot = build_public_snapshot(record)
    impact = snapshot["results"][0]["liquidity"]["impact"]
    assert impact["status"] == "success"
    assert impact["quality"] == "unrated"
    assert impact["impact_by_notional"][0]["buy"]["slippage_bps"] == 8.2
    assert impact["impact_by_notional"][0]["sell"]["complete"] is False
    encoded = json.dumps(snapshot, ensure_ascii=False)
    assert "must-not-leak" not in encoded
    assert "raw_order_book" not in encoded


def test_public_snapshot_publishes_only_explicit_coin_underlyings():
    record = sample_record()
    record["result"]["results"] = [
        {
            "symbol": "COINUSDT",
            "status": "success",
            "market_context": {"underlying_type": "COIN"},
        },
        {
            "symbol": "STOCKUSDT",
            "status": "success",
            "market_context": {"underlying_type": "STOCK"},
        },
        {
            "symbol": "UNKNOWNUSDT",
            "status": "success",
            "market_context": {},
        },
    ]

    snapshot = build_public_snapshot(record)

    assert [item["symbol"] for item in snapshot["results"]] == ["COINUSDT"]
    assert snapshot["results"][0]["underlying_type"] == "COIN"
