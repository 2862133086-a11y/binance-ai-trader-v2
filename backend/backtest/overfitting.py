"""Combinatorially symmetric cross-validation for backtest overfitting.

This is a research diagnostic over caller-supplied, non-overlapping slice returns.
It never selects, promotes, or deploys a strategy.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import math
import statistics


def _finite_number(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _average_rank_percentiles(values):
    """Return average-tie ranks normalized to [0, 1], worst to best."""
    count = len(values)
    ordered = sorted(values)
    result = []
    for value in values:
        lower = sum(1 for item in ordered if item < value)
        equal = sum(1 for item in ordered if item == value)
        average_rank = lower + (equal + 1) / 2
        result.append((average_rank - 1) / (count - 1))
    return result


def evaluate_probability_of_backtest_overfitting(strategies):
    """Estimate PBO with CSCV from equal-length, non-overlapping slice returns.

    Input:
      [
        {"strategy_id": "candidate_a", "slice_returns": [0.01, ...]},
        ...
      ]

    Each row is one strategy and each return is the arithmetic return for one
    equal-duration, non-overlapping time slice. The number of slices must be
    even (4..16). Complementary partitions are counted once by requiring slice
    zero to belong to the in-sample half.
    """
    if not isinstance(strategies, list) or not 2 <= len(strategies) <= 100:
        raise ValueError("strategies必须包含2到100个候选策略")
    normalized = []
    seen = set()
    slice_count = None
    for index, item in enumerate(strategies):
        if not isinstance(item, dict):
            raise ValueError(f"第{index + 1}个策略记录必须是对象")
        strategy_id = item.get("strategy_id")
        returns = item.get("slice_returns")
        if (
            not isinstance(strategy_id, str)
            or not strategy_id.strip()
            or len(strategy_id.strip()) > 128
        ):
            raise ValueError(f"第{index + 1}个策略ID无效")
        strategy_id = strategy_id.strip()
        if strategy_id in seen:
            raise ValueError("strategy_id不能重复")
        seen.add(strategy_id)
        if not isinstance(returns, list):
            raise ValueError(f"{strategy_id}的slice_returns必须是列表")
        if slice_count is None:
            slice_count = len(returns)
        if len(returns) != slice_count:
            raise ValueError("所有策略必须使用相同数量的时间切片")
        if any(not _finite_number(value) for value in returns):
            raise ValueError(f"{strategy_id}包含非有限切片收益")
        normalized.append((strategy_id, [float(value) for value in returns]))

    if slice_count is None or slice_count < 4 or slice_count > 16 or slice_count % 2:
        raise ValueError("时间切片数量必须是4到16之间的偶数")
    normalized.sort(key=lambda item: item[0])
    strategy_ids = [item[0] for item in normalized]
    matrix = [item[1] for item in normalized]
    half = slice_count // 2
    partitions = (
        split for split in itertools.combinations(range(slice_count), half)
        if 0 in split
    )

    pbo_weight = 0.0
    selected_percentiles = []
    selection_counts = {strategy_id: 0 for strategy_id in strategy_ids}
    evidence = []
    split_count = 0
    for in_sample_tuple in partitions:
        in_sample = set(in_sample_tuple)
        out_sample = [
            index for index in range(slice_count)
            if index not in in_sample
        ]
        try:
            in_scores = [
                math.fsum(row[index] for index in in_sample_tuple) / half
                for row in matrix
            ]
            out_scores = [
                math.fsum(row[index] for index in out_sample) / half
                for row in matrix
            ]
        except OverflowError:
            raise ValueError("时间切片收益汇总溢出") from None
        if any(
            not math.isfinite(value)
            for value in (*in_scores, *out_scores)
        ):
            raise ValueError("时间切片收益汇总必须是有限数")
        best_score = max(in_scores)
        selected = [
            index for index, score in enumerate(in_scores)
            if score == best_score
        ]
        percentiles = _average_rank_percentiles(out_scores)
        selected_ranks = [percentiles[index] for index in selected]
        split_pbo = math.fsum(
            1.0 if rank < 0.5 else 0.5 if rank == 0.5 else 0.0
            for rank in selected_ranks
        ) / len(selected)
        pbo_weight += split_pbo
        selected_percentiles.extend(selected_ranks)
        for index in selected:
            selection_counts[strategy_ids[index]] += 1
        evidence.append({
            "in_sample_slices": list(in_sample_tuple),
            "out_of_sample_slices": out_sample,
            "in_sample_best_strategies": [strategy_ids[index] for index in selected],
            "selected_oos_rank_percentiles": selected_ranks,
            "split_pbo_weight": split_pbo,
        })
        split_count += 1

    if split_count == 0:
        raise ValueError("无法生成CSCV分割")
    encoded = json.dumps(
        evidence, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    )
    return {
        "status": "success",
        "method": "combinatorially_symmetric_cross_validation",
        "strategy_count": len(strategy_ids),
        "slice_count": slice_count,
        "split_count": split_count,
        "pbo_probability": pbo_weight / split_count,
        "median_selected_oos_rank_percentile": statistics.median(
            selected_percentiles
        ),
        "selection_counts": selection_counts,
        "split_evidence_sha256": hashlib.sha256(
            encoded.encode("utf-8")
        ).hexdigest(),
        "sample_splits": evidence[:20],
        "sample_splits_truncated": len(evidence) > 20,
        "automatic_strategy_selection": False,
        "strategy_promotion_authorized": False,
        "deployment_authorized": False,
        "warning": (
            "PBO仅是候选策略集合在调用方提供的等长、非重叠时间切片上的过拟合诊断；"
            "它不能消除幸存者偏差、数据挖掘偏差或市场制度变化，也不构成未来收益预测。"
            "切片定义、策略候选全集和收益计算必须独立审计。"
        ),
    }
