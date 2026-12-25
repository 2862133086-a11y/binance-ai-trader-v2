import pytest

from backend.backtest.fill_slippage_calibration import (
    build_fill_slippage_calibration_report,
)


def _sample(i, *, side="BUY", fill="100.1", arrival="100", fee="0.04", latency=40):
    return {"symbol": "BTCUSDT", "regime": "normal", "side": side,
            "timestamp_ms": 1_700_000_000_000 + i,
            "arrival_mid_price": arrival, "fill_price": fill,
            "filled_quantity": "1", "fee_quote": fee, "latency_ms": latency}


def test_paper_fill_slippage_report_uses_temporal_holdout_and_never_updates_execution():
    report = build_fill_slippage_calibration_report([_sample(i) for i in range(30)])
    group = report["groups"][0]
    assert report["sample_count"] == 30
    assert group["train_count"] == 21
    assert group["validation_count"] == 9
    assert group["calibration_evidence_sufficient"] is True
    assert group["training_median_slippage_bps"] == pytest.approx(10)
    assert group["training_median_fee_bps"] == pytest.approx(0.04 / 100.1 * 10_000)
    assert report["parameter_updates_applied"] is False
    assert report["trading_authorized"] is False


def test_sell_slippage_sign_is_reversed():
    report = build_fill_slippage_calibration_report(
        [_sample(i, side="SELL", fill="99.9") for i in range(30)])
    assert report["groups"][0]["training_median_slippage_bps"] == pytest.approx(10)


def test_insufficient_samples_are_not_calibration_ready():
    report = build_fill_slippage_calibration_report([_sample(i) for i in range(10)])
    assert report["groups"][0]["calibration_evidence_sufficient"] is False
    assert report["groups"][0]["validation_median_absolute_error_bps"] is None


@pytest.mark.parametrize("changes", [
    {"arrival_mid_price": "NaN"}, {"fill_price": "0"},
    {"filled_quantity": "-1"}, {"fee_quote": "-0.1"},
    {"latency_ms": -1}, {"timestamp_ms": True}, {"side": "SHORT"},
])
def test_bad_fill_evidence_fails_closed(changes):
    row = _sample(1)
    row.update(changes)
    with pytest.raises(ValueError):
        build_fill_slippage_calibration_report([row])


def test_duplicate_timestamps_in_same_group_are_rejected():
    rows = [_sample(1), _sample(1)]
    with pytest.raises(ValueError):
        build_fill_slippage_calibration_report(rows)
