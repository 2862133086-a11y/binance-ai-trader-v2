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
