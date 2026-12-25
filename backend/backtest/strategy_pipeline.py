"""将策略注册表版本、同一数据集哈希和Walk-forward对比串成实验流水线。

只登记实验结果，不自动选择策略、不晋级、不部署。
"""

import hashlib
import json
import math
import statistics
import uuid

from backend.backtest.data_snooping import (
    apply_holm_bonferroni,
    evaluate_deflated_sharpe_ratio,
)
from backend.backtest.overfitting import evaluate_probability_of_backtest_overfitting

from backend.backtest.strategy_lab import run_strategy_experiments
from backend.backtest.market_regime import (
    classify_market_regimes,
    summarize_trades_by_regime,
)
from backend.backtest.strategy_readiness import evaluate_strategy_readiness
from backend.backtest.directional_metrics import (
    evaluate_short_side_readiness,
    summarize_directional_performance,
)
from backend.market_data.data_validator import validate_kline
from backend.market_data.kline_integrity_checker import KlineIntegrityChecker


def _dataset_digest(prices, metadata):
    try:
        canonical = json.dumps(
            {"metadata": metadata, "klines": prices},
            ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"回测数据集无法规范化：{error}") from None
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _aggregate_metrics(walk_forward_result):
    folds = walk_forward_result["folds"]
    metrics = [fold["metrics"] for fold in folds]
    returns = [float(item["total_return"]) for item in metrics]
    drawdowns = [float(item["max_drawdown"]) for item in metrics]
    win_rates = [float(item["win_rate"]) for item in metrics]
    profit_factors = [
        float(item["profit_factor"])
        for item in metrics
        if isinstance(item.get("profit_factor"), (int, float))
        and not isinstance(item.get("profit_factor"), bool)
        and math.isfinite(float(item["profit_factor"]))
    ]
    return {
        "fold_count": len(folds),
        "total_trades": sum(int(item["total_trades"]) for item in metrics),
        "bankrupt_folds": sum(bool(item["bankrupt"]) for item in metrics),
        "mean_total_return_pct": round(statistics.fmean(returns), 6),
        "median_total_return_pct": round(statistics.median(returns), 6),
        "worst_total_return_pct": round(min(returns), 6),
        "mean_max_drawdown_pct": round(statistics.fmean(drawdowns), 6),
        "worst_max_drawdown_pct": round(max(drawdowns), 6),
        "mean_win_rate_pct": round(statistics.fmean(win_rates), 6),
        "mean_finite_profit_factor": (
            round(statistics.fmean(profit_factors), 6)
            if profit_factors else None
        ),
        "infinite_profit_factor_folds": sum(
            item.get("profit_factor") == "infinity" for item in metrics
        ),
    }



def _collect_global_fold_trades(walk_forward_result):
    """将每折局部entry_index映射回完整数据集索引。"""
    if not isinstance(walk_forward_result, dict):
        raise ValueError("Walk-forward结果格式无效")
    folds = walk_forward_result.get("folds")
    if not isinstance(folds, list):
        raise ValueError("Walk-forward折列表无效")
    collected = []
    for fold_number, fold in enumerate(folds, start=1):
        if not isinstance(fold, dict):
            raise ValueError(f"第{fold_number}折格式无效")
        warmup_start = fold.get("warmup_start")
        test_start = fold.get("test_start")
        test_end = fold.get("test_end")
        fold_result = fold.get("result")
        if (
            isinstance(warmup_start, bool)
            or not isinstance(warmup_start, int)
            or warmup_start < 0
            or isinstance(test_start, bool)
            or not isinstance(test_start, int)
            or test_start < warmup_start
            or isinstance(test_end, bool)
            or not isinstance(test_end, int)
            or test_end <= test_start
            or not isinstance(fold_result, dict)
            or not isinstance(fold_result.get("trades"), list)
        ):
            raise ValueError(f"第{fold_number}折交易窗口或结果无效")
        fold_length = test_end - warmup_start
        for trade_number, trade in enumerate(fold_result["trades"], start=1):
            if not isinstance(trade, dict):
                raise ValueError(f"第{fold_number}折第{trade_number}笔交易格式无效")
            local_entry_index = trade.get("entry_index")
            if (
                isinstance(local_entry_index, bool)
                or not isinstance(local_entry_index, int)
                or not 0 <= local_entry_index < fold_length
            ):
                raise ValueError(
                    f"第{fold_number}折第{trade_number}笔交易entry_index无效"
                )
            global_entry_index = warmup_start + local_entry_index
            signal_index = global_entry_index - 1
            if (
                not test_start <= signal_index < test_end
                or not test_start <= global_entry_index < test_end
            ):
                raise ValueError(
                    f"第{fold_number}折第{trade_number}笔交易的信号/成交索引不在样本外测试区间"
                )
            normalized = dict(trade)
            normalized["entry_index"] = global_entry_index
            normalized["execution_entry_index"] = global_entry_index
            normalized["regime_index"] = signal_index
            normalized["walk_forward_fold"] = fold.get("fold", fold_number)
            collected.append(normalized)
    return collected

def run_registered_strategy_experiments(
    *,
    registry,
    strategy_id,
    versions,
    prices,
    dataset_metadata,
    strategy_builder,
    created_by,
    warmup_candles=100,
    test_candles=500,
    step_candles=None,
    engine_config=None,
    minimum_folds=3,
    regime_config=None,
    readiness_config=None,
    short_readiness_config=None,
):
    """对注册表中的多个不可变版本使用同一数据和切分执行样本外实验。"""
    if registry is None or not callable(getattr(registry, "get_version", None)):
        raise ValueError("registry必须是StrategyRegistry")
    if (
        not isinstance(versions, (list, tuple))
        or len(versions) < 2
        or len(set(versions)) != len(versions)
        or any(
            isinstance(version, bool) or not isinstance(version, int) or version <= 0
            for version in versions
        )
    ):
        raise ValueError("versions必须包含至少两个唯一正整数版本")
    if not callable(strategy_builder):
        raise ValueError("strategy_builder必须可调用")
    if not isinstance(created_by, str) or not created_by.strip():
        raise ValueError("created_by必须是非空字符串")
    if (
        isinstance(minimum_folds, bool)
        or not isinstance(minimum_folds, int)
        or minimum_folds < 2
    ):
        raise ValueError("minimum_folds必须至少为2")
    if not isinstance(dataset_metadata, dict):
        raise ValueError("dataset_metadata必须是对象")
    if (
        dataset_metadata.get("market") not in {"spot", "futures"}
        or not isinstance(dataset_metadata.get("symbol"), str)
        or not dataset_metadata["symbol"].strip()
        or not isinstance(dataset_metadata.get("interval"), str)
    ):
        raise ValueError("dataset_metadata必须包含market/symbol/interval")
    if not isinstance(prices, list) or len(prices) < 3:
        raise ValueError("prices必须是至少3根K线的列表")
    for index, candle in enumerate(prices):
        if not validate_kline(candle):
            raise ValueError(f"第{index + 1}根回测K线无效")
    interval = dataset_metadata["interval"]
    if interval != "1M":
        integrity = KlineIntegrityChecker(interval).check(
            prices,
            current_time=prices[-1]["close_time"] + 1,
        )
        if not integrity.get("valid"):
            raise ValueError("回测数据集未通过K线连续性检查")
    else:
        for previous, current in zip(prices, prices[1:]):
            if current["open_time"] <= previous["open_time"]:
                raise ValueError("月K线开盘时间必须严格递增")

    if regime_config is None:
        regime_config = {}
    if not isinstance(regime_config, dict):
        raise ValueError("regime_config必须是字典")
    allowed_regime_fields = {
        "fast_period",
        "slow_period",
        "atr_period",
        "volatility_lookback",
        "trend_threshold",
        "volatility_multiplier",
    }
    if set(regime_config) - allowed_regime_fields:
        raise ValueError("regime_config包含未知参数")
    regime_result = classify_market_regimes(prices, **regime_config)
    regime_summary = {
        "status": regime_result["status"],
        "candles": regime_result["candles"],
        "classified_candles": regime_result["classified_candles"],
        "regime_counts": regime_result["regime_counts"],
        "lookahead_safe": regime_result["lookahead_safe"],
        "method": regime_result["method"],
    }

    data_hash = _dataset_digest(prices, dataset_metadata)
    configs = {}
    factories = {}
    for version in versions:
        record = registry.get_version(strategy_id, version)
        if record is None:
            raise ValueError(f"策略版本不存在：{version}")
        config = record["config"]
        if not isinstance(config, dict):
            raise ValueError(f"策略版本配置无效：{version}")
        configs[version] = config
        factories[f"version_{version}"] = (
            lambda config=config: strategy_builder(config)
        )

    result = run_strategy_experiments(
        prices=prices,
        strategy_factories=factories,
        warmup_candles=warmup_candles,
        test_candles=test_candles,
        step_candles=step_candles,
        engine_config=engine_config or {},
    )
    experiment_names = list(result["experiments"])
    if not experiment_names:
        raise ValueError("实验未产生有效结果")
    fold_counts = {
        item["total_folds"]
        for item in result["experiments"].values()
    }
    if len(fold_counts) != 1 or next(iter(fold_counts)) < minimum_folds:
        raise ValueError("Walk-forward样本外折数不足或各版本切分不一致")

    # Use non-overlapping walk-forward OOS folds as periodic samples.
    # These diagnostics never select, promote, or deploy a strategy.
    fold_returns = {}
    dsr_results = {}
    for version in versions:
        name = f"version_{version}"
        folds = result["experiments"][name]["folds"]
        returns = [float(fold["metrics"]["total_return"]) for fold in folds]
        fold_returns[name] = returns
        if len(returns) < 3:
            dsr_results[name] = {
                "status": "insufficient_data",
                "reason": "walk_forward_folds_below_three",
                "effective_trials_scope": "strategy_versions_in_current_pipeline_run_only",
                "deployment_authorized": False,
                "strategy_promotion_authorized": False,
            }
            continue
        try:
            dsr_result = evaluate_deflated_sharpe_ratio(
                returns, effective_trials=len(versions),
            )
            dsr_result["effective_trials_scope"] = (
                "strategy_versions_in_current_pipeline_run_only"
            )
            dsr_result["warning"] += (
                " 本流水线的effective_trials目前只按本次提交的版本数估计，"
                "未包含此前未登记/未提交的调参尝试；它不是完整研究历史的试验总数。"
            )
            dsr_results[name] = dsr_result
        except ValueError as error:
            # Constant/degenerate fold returns cannot produce a valid Sharpe.
            # Keep the research run available and report the diagnostic gap.
            dsr_results[name] = {
                "status": "insufficient_data",
                "reason": str(error),
                "effective_trials_scope": "strategy_versions_in_current_pipeline_run_only",
                "deployment_authorized": False,
                "strategy_promotion_authorized": False,
            }

    if all(item.get("status") == "success" for item in dsr_results.values()):
        holm_result = apply_holm_bonferroni([
            1.0 - dsr_results[f"version_{version}"]["deflated_sharpe_probability"]
            for version in versions
        ])
        multiple_testing = {
            f"version_{version}": {
                **holm_result["results"][index],
                "status": holm_result["status"],
                "family_wise_error_control": holm_result["family_wise_error_control"],
                "family_size": holm_result["family_size"],
                "family_scope": "all_strategy_versions_in_current_pipeline_run",
                "automatic_strategy_selection": False,
                "strategy_promotion_authorized": False,
                "deployment_authorized": False,
            }
            for index, version in enumerate(versions)
        }
    else:
        # Do not silently test only the subset with computable Sharpe values.
        multiple_testing = {
            f"version_{version}": {
                "status": "insufficient_data",
                "reason": "incomplete_dsr_family",
                "family_wise_error_control": False,
                "family_scope": "all_strategy_versions_in_current_pipeline_run",
            }
            for version in versions
        }

    pbo_result = None
    reference_returns = next(iter(fold_returns.values()))
    if 4 <= len(reference_returns) <= 16 and len(reference_returns) % 2 == 0:
        pbo_result = evaluate_probability_of_backtest_overfitting([
            {
                "strategy_id": f"version_{version}",
                "slice_returns": fold_returns[f"version_{version}"],
            }
            for version in versions
        ])
        pbo_result["input_scope"] = "non_overlapping_walk_forward_oos_fold_returns"

    run_id = uuid.uuid4().hex
    records = []
    regime_attributions = {}
    readiness_results = {}
    directional_results = {}
    short_readiness_results = {}
    for version in versions:
        name = f"version_{version}"
        metrics = _aggregate_metrics(result["experiments"][name])
        attributed_trades = _collect_global_fold_trades(
            result["experiments"][name]
        )
        regime_attribution = summarize_trades_by_regime(
            {"trades": attributed_trades},
            regime_result,
            index_field="regime_index",
        )
        readiness = evaluate_strategy_readiness(
            result["experiments"][name],
            readiness_config,
        )
        directional_performance = summarize_directional_performance(
            attributed_trades,
            initial_balance=(engine_config or {}).get("initial_balance", 200.0),
        )
        short_readiness = evaluate_short_side_readiness(
            directional_performance,
            short_readiness_config,
        )
        comparison_summary = next(
            (
                item for item in result["comparison"]["summaries"]
                if item["strategy"] == name
            ),
            None,
        )
        if comparison_summary is None:
            raise ValueError(f"缺少策略对比汇总：{name}")
        metrics.update({
            "experiment_run_id": run_id,
            "strategy_id": strategy_id,
            "strategy_version": version,
            "dataset_metadata": dataset_metadata,
            "comparison": comparison_summary,
            "market_regime_summary": regime_summary,
            "market_regime_method": regime_summary["method"],
            "market_regime_attribution": regime_attribution,
            "market_regime_attribution_scope": "walk_forward_fold_signal_candle_trade_observations",
            "promotion_readiness": readiness,
            "directional_performance": directional_performance,
            "short_side_readiness": short_readiness,
            "deflated_sharpe_ratio": dsr_results[name],
            "holm_multiple_testing": multiple_testing[name],
            "pbo_diagnostic": pbo_result,
            "selected_strategy": None,
            "deployment_authorized": False,
        })
        regime_attributions[name] = regime_attribution
        readiness_results[name] = readiness
        directional_results[name] = directional_performance
        short_readiness_results[name] = short_readiness
        stored = registry.record_experiment(
            strategy_id,
            version,
            data_hash,
            metrics,
            created_by=created_by,
            notes=f"walk-forward run {run_id}",
        )
        records.append(stored)

    return {
        "status": "success",
        "experiment_run_id": run_id,
        "strategy_id": strategy_id,
        "versions": list(versions),
        "dataset_sha256": data_hash,
        "dataset_metadata": dataset_metadata,
        "experiments": result["experiments"],
        "comparison": result["comparison"],
        "market_regime_summary": regime_summary,
        "market_regime_attribution": regime_attributions,
        "promotion_readiness": readiness_results,
        "directional_performance": directional_results,
        "short_side_readiness": short_readiness_results,
        "deflated_sharpe_ratio": dsr_results,
        "holm_multiple_testing": multiple_testing,
        "pbo_diagnostic": pbo_result,
        "registry_records": records,
        "selected_strategy": None,
        "deployment_authorized": False,
    }
