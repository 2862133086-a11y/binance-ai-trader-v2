from backend.backtest.pattern_oos_validation import _metrics


def test_directional_metrics_are_separate_from_large_move_event_metrics():
    rows = [
        {
            "candidate": True, "actual_positive": True, "false_breakout": False,
            "realized_r": 1.0, "regime": "trend_up_low_vol",
            "predicted_direction": "up", "future_direction": "up",
        },
        {
            "candidate": True, "actual_positive": False, "false_breakout": True,
            "realized_r": -1.0, "regime": "range_high_vol",
            "predicted_direction": "down", "future_direction": "up",
        },
        {
            "candidate": False, "actual_positive": True, "false_breakout": False,
            "realized_r": None, "regime": "trend_down_low_vol",
            "predicted_direction": None, "future_direction": "down",
        },
        {
            "candidate": True, "actual_positive": False, "false_breakout": False,
            "realized_r": 0.0, "regime": "range_low_vol",
            "predicted_direction": "up", "future_direction": "neutral",
        },
    ]

    result = _metrics(rows, positive_r_threshold=0.0)

    assert result["precision"] == 0.33333333
    assert result["recall"] == 0.5
    directional = result["directional_metrics"]
    assert directional["directional_precision"] == 0.5
    assert directional["directional_recall"] == round(1 / 3, 8)
    assert directional["candidate_with_labeled_future_direction_count"] == 2
    assert directional["labeled_future_direction_count"] == 3
    assert directional["confusion"] == {"tp": 1, "fp": 1, "fn": 2}
    assert result["candidate_positive_net_r_rate"] == round(1 / 3, 8)
    intervals = result["confidence_intervals_95_wilson"]
    assert intervals["precision"][0] < result["precision"] < intervals["precision"][1]
    assert intervals["false_breakout_rate"] is not None
    assert directional["confidence_intervals_95_wilson"]["directional_precision"] is not None


def test_walk_forward_keeps_direction_labels_for_oos_metrics():
    from backend.backtest.pattern_oos_validation import evaluate_pattern_walk_forward

    rows = []
    for index in range(28):
        candidate = index in {21, 22, 23}
        predicted = {21: "up", 22: "down", 23: "up"}.get(index)
        future = {21: "up", 22: "up", 23: "neutral", 24: "down", 27: "up"}.get(
            index, "neutral"
        )
        rows.append({
            "timestamp_ms": index * 60_000,
            "candidate": candidate,
            "actual_positive": index in {21, 22, 24, 27},
            "false_breakout": index == 22,
            "realized_r": 1.0 if index == 21 else -1.0 if index == 22 else 0.2,
            "regime": "trend_up_low_vol",
            "predicted_direction": predicted,
            "future_direction": future,
        })

    result = evaluate_pattern_walk_forward(
        rows, pattern="bull_flag", min_train=20, test_size=5, embargo_bars=1
    )
    directional = result["metrics"]["directional_metrics"]
    assert result["fold_count"] == 2
    assert directional["directional_precision"] == 0.5
    assert directional["directional_recall"] == 0.25
    assert directional["confusion"] == {"tp": 1, "fp": 1, "fn": 3}
