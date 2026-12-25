import pytest

from backend.backtest.funding_forecast_model_comparison import (
    compare_funding_forecast_models,
)


def _rows(count=40):
    start = 1_700_000_000_000
    return [
        {"timestamp_ms": start + i * 8 * 3_600_000,
         "funding_rate": 0.0002 + (0.0001 if i % 3 else -0.00005),
         "symbol": "BTCUSDT", "regime": "quiet" if i % 2 else "volatile"}
        for i in range(count)
    ]


def test_model_comparison_uses_only_prior_settlements_and_reports_strata():
    result = compare_funding_forecast_models(_rows())
    assert result["status"] == "success"
    assert result["evaluated_settlements"] == 20
    assert set(result["models"]) == {
        "last_observation", "rolling_mean", "rolling_median", "ewma"
    }
    assert sum(x["count"] for x in result["by_utc_year"]["ewma"].values()) == 20
    assert sum(x["count"] for x in result["by_regime"]["ewma"].values()) == 20
    assert result["automatic_model_selection"] is False
    assert result["trading_authorized"] is False


def test_model_comparison_time_window_and_insufficient_data():
    rows = _rows(30)
    result = compare_funding_forecast_models(
        rows, min_train=10, start_timestamp_ms=rows[20]["timestamp_ms"],
        end_timestamp_ms=rows[24]["timestamp_ms"],
    )
    assert result["evaluated_settlements"] == 5
    short = compare_funding_forecast_models(_rows(5))
    assert short["status"] == "insufficient_data"


@pytest.mark.parametrize("mutate", [
    lambda rows: rows[2].update(timestamp_ms=rows[1]["timestamp_ms"]),
    lambda rows: rows[2].update(funding_rate=float("nan")),
    lambda rows: rows[2].update(symbol="ETHUSDT"),
    lambda rows: rows[2].update(regime=""),
])
def test_model_comparison_rejects_bad_or_mixed_data(mutate):
    rows = _rows()
    mutate(rows)
    with pytest.raises(ValueError):
        compare_funding_forecast_models(rows)


def test_model_comparison_rejects_invalid_configuration():
    with pytest.raises(ValueError):
        compare_funding_forecast_models(_rows(), min_train=2)
    with pytest.raises(ValueError):
        compare_funding_forecast_models(_rows(), ewma_half_life=float("inf"))
