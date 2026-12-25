import pytest

from backend.backtest.overfitting import (
    evaluate_probability_of_backtest_overfitting,
)


def test_cscv_detects_an_in_sample_winner_that_fails_out_of_sample():
    result = evaluate_probability_of_backtest_overfitting([
        {
            "strategy_id": "unstable",
            "slice_returns": [0.3, 0.3, 0.3, -0.1, -0.1, -0.1],
        },
        {
            "strategy_id": "stable",
            "slice_returns": [0.05, 0.05, 0.05, 0.05, 0.05, 0.05],
        },
    ])

    assert result["status"] == "success"
    assert result["method"] == "combinatorially_symmetric_cross_validation"
    assert result["split_count"] == 10
    assert result["pbo_probability"] == pytest.approx(1.0)
    assert result["automatic_strategy_selection"] is False
    assert result["strategy_promotion_authorized"] is False
    assert result["deployment_authorized"] is False
    assert len(result["split_evidence_sha256"]) == 64


def test_cscv_ties_are_deterministic_and_rank_neutral():
    rows = [0.01, -0.02, 0.03, 0.02]
    result = evaluate_probability_of_backtest_overfitting([
        {"strategy_id": "alpha", "slice_returns": rows},
        {"strategy_id": "beta", "slice_returns": rows},
    ])

    assert result["pbo_probability"] == pytest.approx(0.5)
    assert result["selection_counts"] == {"alpha": 3, "beta": 3}
    assert result["sample_splits_truncated"] is False


@pytest.mark.parametrize(
    "strategies",
    [
        [],
        [{"strategy_id": "only", "slice_returns": [0.1, 0.2, 0.3, 0.4]}],
        [
            {"strategy_id": "a", "slice_returns": [0.1, 0.2, 0.3, 0.4]},
            {"strategy_id": "b", "slice_returns": [0.1, 0.2, 0.3]},
        ],
        [
            {"strategy_id": "a", "slice_returns": [0.1, 0.2, 0.3]},
            {"strategy_id": "b", "slice_returns": [0.1, 0.2, 0.3]},
        ],
        [
            {"strategy_id": "a", "slice_returns": [0.1, 0.2, 0.3, float("nan")]},
            {"strategy_id": "b", "slice_returns": [0.1, 0.2, 0.3, 0.4]},
        ],
    ],
)
def test_cscv_rejects_invalid_strategy_return_matrices(strategies):
    with pytest.raises(ValueError):
        evaluate_probability_of_backtest_overfitting(strategies)


def test_cscv_rejects_duplicate_strategy_ids():
    with pytest.raises(ValueError, match="不能重复"):
        evaluate_probability_of_backtest_overfitting([
            {"strategy_id": "same", "slice_returns": [0.1, 0.2, 0.3, 0.4]},
            {"strategy_id": "same", "slice_returns": [0.2, 0.1, 0.4, 0.3]},
        ])


def test_cscv_rejects_overflowing_slice_aggregates():
    with pytest.raises(ValueError, match="汇总溢出"):
        evaluate_probability_of_backtest_overfitting([
            {"strategy_id": "a", "slice_returns": [1e308, 1e308, 1e308, 1e308]},
            {"strategy_id": "b", "slice_returns": [0.1, 0.1, 0.1, 0.1]},
        ])
