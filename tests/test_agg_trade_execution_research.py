import pytest

from backend.backtest.agg_trade_execution_research import (
    build_agg_trade_execution_research_report,
)


def event(trade_id, *, price="100", quantity="1", maker=True, timestamp=None):
    return {
        "s": "BTCUSDT",
        "a": trade_id,
        "T": timestamp or 1700000000000 + trade_id,
        "p": price,
        "q": quantity,
        "m": maker,
    }


def sample(*, regime="bullish_normal", queue="1", events=None):
    return {
        "sample_id": "case-1",
        "regime": regime,
        "symbol": "BTCUSDT",
        "side": "BUY",
        "limit_price": "100",
        "order_quantity": "2",
        "queue_ahead_quantity": queue,
        "events": events or [event(1), event(2)],
    }


def test_queue_sensitivity_reports_lower_fill_for_larger_queue():
    report = build_agg_trade_execution_research_report(
        [sample()], queue_ahead_multipliers=[0, 1, 2]
    )
    scenarios = report["samples"][0]["scenarios"]
    assert [item["fill_ratio"] for item in scenarios] == [1.0, 0.5, 0.0]
    assert report["execution_enabled"] is False
    assert report["automatic_strategy_selection"] is False
    assert "不是实测成交率" in report["warning"]


def test_groups_scenarios_by_supplied_market_regime():
    report = build_agg_trade_execution_research_report([
        sample(regime="bullish_high"),
        {**sample(regime="bearish_low"), "sample_id": "case-2"},
    ], queue_ahead_multipliers=[0, 1])
    assert [item["regime"] for item in report["regime_summaries"]] == [
        "bearish_low", "bullish_high"
    ]
    assert all(item["scenario_count"] == 2 for item in report["regime_summaries"])


@pytest.mark.parametrize("bad", [
    None, [], {}, [sample(regime="")], [sample(queue="-1")],
    [sample(events=[event(3), event(1)])],
])
def test_rejects_invalid_or_incomplete_research_samples(bad):
    with pytest.raises(ValueError):
        build_agg_trade_execution_research_report(bad)


@pytest.mark.parametrize("multipliers", [[], [1, 1], [-1], [float("inf")], [True]])
def test_rejects_invalid_queue_multiplier_scenarios(multipliers):
    with pytest.raises(ValueError):
        build_agg_trade_execution_research_report(
            [sample()], queue_ahead_multipliers=multipliers
        )


def test_rejects_excessive_sample_count():
    with pytest.raises(ValueError):
        build_agg_trade_execution_research_report([sample()] * 1001)



def test_non_matching_aggressor_side_does_not_create_a_fill():
    report = build_agg_trade_execution_research_report([
        sample(events=[event(1, maker=False), event(2, maker=False)])
    ], queue_ahead_multipliers=[0])
    assert report["samples"][0]["scenarios"][0]["status"] == "no_fill"
    assert report["samples"][0]["scenarios"][0]["fill_ratio"] == 0.0


def test_rejects_extreme_queue_multiplier():
    with pytest.raises(ValueError):
        build_agg_trade_execution_research_report(
            [sample()], queue_ahead_multipliers=[1e300]
        )



def test_report_surfaces_trade_id_gap_as_coverage_warning():
    report = build_agg_trade_execution_research_report([
        sample(events=[event(10), event(12)])
    ], queue_ahead_multipliers=[1])
    scenario = report["samples"][0]["scenarios"][0]
    summary = report["regime_summaries"][0]
    assert scenario["id_gap_count"] == 1
    assert scenario["id_sequence_contiguous"] is False
    assert summary["scenarios_with_id_gaps"] == 1
