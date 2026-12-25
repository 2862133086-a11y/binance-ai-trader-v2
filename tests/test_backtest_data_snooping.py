import pytest

from backend.backtest.data_snooping import evaluate_deflated_sharpe_ratio

RETURNS = [0.012, -0.004, 0.009, 0.006, -0.003, 0.011, 0.004, 0.008, -0.002, 0.010, 0.005, 0.007, -0.001, 0.013]


def test_dsr_probability_is_bounded_and_penalizes_more_trials():
    one = evaluate_deflated_sharpe_ratio(RETURNS, effective_trials=1)
    many = evaluate_deflated_sharpe_ratio(RETURNS, effective_trials=100)
    assert 0 <= one["deflated_sharpe_probability"] <= 1
    assert 0 <= many["deflated_sharpe_probability"] <= 1
    assert one["expected_max_sharpe_under_null"] == 0
    assert many["expected_max_sharpe_under_null"] > 0
    assert many["deflated_sharpe_probability"] < one["deflated_sharpe_probability"]
    assert one["deployment_authorized"] is False
    assert one["strategy_promotion_authorized"] is False


def test_dsr_uses_periodic_risk_free_rate():
    base = evaluate_deflated_sharpe_ratio(RETURNS, effective_trials=5)
    adjusted = evaluate_deflated_sharpe_ratio(RETURNS, effective_trials=5, risk_free_rate=0.001)
    assert adjusted["mean_excess_return_per_period"] < base["mean_excess_return_per_period"]


@pytest.mark.parametrize("returns,trials,rf", [
    ([0.1, 0.1], 2, 0), ([0.1, 0.1, 0.1], 2, 0),
    ([0.1, float("nan"), 0.2], 2, 0), ([0.1, 0.2, 0.3], 0, 0),
    ([0.1, 0.2, 0.3], True, 0), ([0.1, 0.2, 0.3], 2, float("inf")),
])
def test_dsr_rejects_invalid_inputs(returns, trials, rf):
    with pytest.raises(ValueError):
        evaluate_deflated_sharpe_ratio(returns, effective_trials=trials, risk_free_rate=rf)


def test_dsr_rejects_overflowing_moments():
    with pytest.raises(ValueError):
        evaluate_deflated_sharpe_ratio([1e308, -1e308, 1e308, -1e308], effective_trials=2)


def test_holm_bonferroni_controls_familywise_error_and_preserves_order():
    from backend.backtest.data_snooping import apply_holm_bonferroni

    result = apply_holm_bonferroni([0.01, 0.04, 0.03, 0.2], alpha=0.05)
    assert result["status"] == "success"
    assert result["family_size"] == 4
    assert [row["original_index"] for row in result["results"]] == [0, 1, 2, 3]
    assert [row["adjusted_p_value"] for row in result["results"]] == [0.04, 0.06, 0.06, 0.2]
    assert [row["reject_null"] for row in result["results"]] == [True, False, False, False]
    assert result["strategy_promotion_authorized"] is False


@pytest.mark.parametrize("p_values,alpha", [
    ([], 0.05), ([True], 0.05), ([float("nan")], 0.05),
    ([-0.1], 0.05), ([1.1], 0.05), ([0.1], 1.0),
])
def test_holm_bonferroni_rejects_invalid_inputs(p_values, alpha):
    from backend.backtest.data_snooping import apply_holm_bonferroni

    with pytest.raises(ValueError):
        apply_holm_bonferroni(p_values, alpha=alpha)


def test_holm_bonferroni_controls_familywise_error_and_preserves_order():
    from backend.backtest.data_snooping import apply_holm_bonferroni

    result = apply_holm_bonferroni([0.01, 0.04, 0.03, 0.2], alpha=0.05)
    assert result["status"] == "success"
    assert result["family_size"] == 4
    assert [row["original_index"] for row in result["results"]] == [0, 1, 2, 3]
    assert [row["adjusted_p_value"] for row in result["results"]] == [0.04, 0.09, 0.09, 0.2]
    assert [row["reject_null"] for row in result["results"]] == [True, False, False, False]
    assert result["strategy_promotion_authorized"] is False


@pytest.mark.parametrize("p_values,alpha", [
    ([], 0.05), ([True], 0.05), ([float("nan")], 0.05),
    ([-0.1], 0.05), ([1.1], 0.05), ([0.1], 1.0),
])
def test_holm_bonferroni_rejects_invalid_inputs(p_values, alpha):
    from backend.backtest.data_snooping import apply_holm_bonferroni

    with pytest.raises(ValueError):
        apply_holm_bonferroni(p_values, alpha=alpha)
