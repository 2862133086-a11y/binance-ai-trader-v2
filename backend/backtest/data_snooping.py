"""Deflated Sharpe Ratio diagnostic for multiple strategy trials.

The estimate is conditional on caller-supplied net periodic returns and an
effective number of independent trials. It is not a strategy approval signal.
"""
import math
import statistics

_EULER_MASCHERONI = 0.5772156649015329
_NORMAL = statistics.NormalDist()


def _finite_number(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field}必须是有限数字")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{field}必须是有限数字") from None
    if not math.isfinite(result):
        raise ValueError(f"{field}必须是有限数字")
    return result


def evaluate_deflated_sharpe_ratio(returns, *, effective_trials, risk_free_rate=0.0):
    """Estimate the probability that Sharpe exceeds the multiple-testing null.

    Returns must be net periodic returns. effective_trials estimates the
    number of independent trials, not necessarily the raw count of correlated
    parameter combinations.
    """
    if not isinstance(returns, (list, tuple)) or len(returns) < 3:
        raise ValueError("returns必须至少包含3个周期收益")
    values = [_finite_number(value, f"returns[{index}]") for index, value in enumerate(returns)]
    rf = _finite_number(risk_free_rate, "risk_free_rate")
    if (isinstance(effective_trials, bool) or not isinstance(effective_trials, int)
            or not 1 <= effective_trials <= 1_000_000):
        raise ValueError("effective_trials必须是1到1000000之间的整数")
    try:
        excess = [value - rf for value in values]
        mean_excess = statistics.fmean(excess)
        sample_std = statistics.stdev(excess)
        if not math.isfinite(mean_excess) or not math.isfinite(sample_std):
            raise ValueError
        if sample_std <= 0:
            raise ValueError("收益标准差必须大于0")
        sharpe = mean_excess / sample_std
        if not math.isfinite(sharpe):
            raise ValueError
        centered = [value - mean_excess for value in excess]
        n = len(excess)
        second = math.fsum(value * value for value in centered) / n
        third = math.fsum(value ** 3 for value in centered) / n
        fourth = math.fsum(value ** 4 for value in centered) / n
        if second <= 0 or not all(math.isfinite(value) for value in (second, third, fourth)):
            raise ValueError
        skewness = third / (second ** 1.5)
        excess_kurtosis = fourth / (second * second) - 3.0
        if not math.isfinite(skewness) or not math.isfinite(excess_kurtosis):
            raise ValueError
        # Bailey-Lopez de Prado variance approximation; gamma_4 is ordinary kurtosis.
        variance_factor = 1.0 - skewness * sharpe + ((excess_kurtosis + 2.0) / 4.0) * sharpe * sharpe
        if not math.isfinite(variance_factor) or variance_factor <= 0:
            raise ValueError("Sharpe方差修正项无效")
        sharpe_std_error = math.sqrt(variance_factor / (n - 1))
        if not math.isfinite(sharpe_std_error) or sharpe_std_error <= 0:
            raise ValueError("Sharpe标准误无效")
        if effective_trials == 1:
            expected_max_sharpe = 0.0
        else:
            trials = effective_trials
            expected_max_normal = ((1.0 - _EULER_MASCHERONI) * _NORMAL.inv_cdf(1.0 - 1.0 / trials)
                + _EULER_MASCHERONI * _NORMAL.inv_cdf(1.0 - 1.0 / (trials * math.e)))
            expected_max_sharpe = sharpe_std_error * expected_max_normal
        z_score = (sharpe - expected_max_sharpe) / sharpe_std_error
        probability = _NORMAL.cdf(z_score)
        if not all(math.isfinite(value) for value in (expected_max_sharpe, z_score, probability)):
            raise ValueError
    except (ArithmeticError, OverflowError, ValueError) as error:
        if str(error):
            raise ValueError(f"DSR计算失败：{error}") from None
        raise ValueError("DSR计算失败：收益矩或数值范围无效") from None
    return {
        "status": "success", "method": "deflated_sharpe_ratio",
        "observations": len(values), "effective_trials": effective_trials,
        "mean_excess_return_per_period": mean_excess, "sample_std_per_period": sample_std,
        "sharpe_per_period": sharpe, "return_skewness": skewness,
        "return_excess_kurtosis": excess_kurtosis,
        "sharpe_standard_error": sharpe_std_error,
        "expected_max_sharpe_under_null": expected_max_sharpe,
        "deflated_sharpe_probability": probability,
        "automatic_strategy_selection": False, "strategy_promotion_authorized": False,
        "deployment_authorized": False,
        "warning": ("DSR依赖收益分布矩估计及有效独立试验次数；高度相关的参数试验不能简单按原始数量计数。"
            "收益必须扣除手续费、资金费、借贷和滑点。短样本、非平稳市场、候选池遗漏和试验次数估计错误会使结果失真。"
            "该概率不是未来盈利概率，也不自动晋级或部署策略。"),
    }
