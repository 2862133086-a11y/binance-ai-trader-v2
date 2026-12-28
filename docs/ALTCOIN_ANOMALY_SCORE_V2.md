# Altcoin anomaly score v2 (research-only)

The v2 model is a separate, versioned scorer. It does not replace the legacy
anomaly detector, change alert thresholds, or feed TradingEngine.

| Factor | Weight |
|---|---:|
| Price move + realized volatility | 20 |
| Volume anomaly | 20 |
| Moving-average distance | 15 |
| Open-interest change | 20 |
| Taker buy/sell imbalance | 10 |
| Long/short crowding + funding | 5 |
| Order-book depth/spread change | 10 |
| **Total** | **100** |

## Input contract

All inputs are required. Percentage fields use percentage points (3 means 3%);
funding_rate is a decimal rate (0.0001 means 0.01%); taker_buy_ratio is in
[0, 1]; volume_ratio, realized_volatility_ratio and long_short_ratio are
positive multiples/ratios. The order-book fields compare current observations
with a recorded baseline.

If any input is missing, the scorer returns status=incomplete and a null total.
Invalid values return status=invalid_data and a null total. No missing field is
silently converted to zero and weights are not redistributed.

## Initial calibration profile (not yet empirically validated)

- Price movement: absolute 20% reaches its 10-point sub-cap.
- Realized volatility: 3x baseline reaches its 10-point sub-cap.
- Volume: 5x baseline reaches 20 points.
- MA distance: absolute 15% reaches 15 points.
- OI change: absolute 20% reaches 20 points.
- Taker imbalance: 25 percentage points from a balanced 50/50 split reaches 10.
- Funding: absolute 0.10% reaches half of the 5-point factor; long/short ratio
  distance of 1.5 from parity reaches the other half.
- Depth change: absolute 50% reaches half of the 10-point factor; spread change
  of 100% reaches the other half.

These are explicit starting thresholds, not claims of optimal predictive power.
They must be calibrated on historical data and tested out of sample. The
direction field is derived separately from signed price movement; score measures
magnitude, not probability. Liquidity quality is a separate presentation field
and must not be inferred from the anomaly score.

## Data collection still required before dashboard integration

The current public scanner already has OHLCV, a rolling-volume comparison, OI
history, funding-rate context, and a one-shot order-book endpoint. It does not
yet persist a time series of order-book depth/spread snapshots, does not include
taker-buy volume in its normalized Kline contract, and only fetches OI/funding
for alerting symbols. A collector/history baseline and freshness checks must be
added before this scorer can produce production dashboard rows.

This package is research-only. It does not submit orders or change Paper/Live
execution settings.
