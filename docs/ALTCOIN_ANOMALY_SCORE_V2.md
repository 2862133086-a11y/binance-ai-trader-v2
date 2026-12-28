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


## Data freshness gates

A total score is emitted only when all five source timestamps are present and
fresh: price/volume (10 minutes), open interest (15 minutes), funding (24 hours),
global long/short account ratio (15 minutes), and order book (90 seconds).
Timestamps more than 60 seconds in the future are rejected. Missing fields yield
an incomplete score; stale or future observations yield stale_data. Weights are
never redistributed.

## Integrated collection path

The scheduled read-only monitor now provisions a private SQLite database beside
its private JSONL scan log. For each selected contract it records a top-20
order-book snapshot and requests OI/funding plus public global long/short ratio.
After a five-minute baseline is available, the scanner assembles the v2 score.
The first observation intentionally remains incomplete while the baseline is
being accumulated. Public snapshots expose only allowlisted score components,
direction and liquidity metrics; raw funding and account-level context remain
private.


## V2.2 revised eight-factor specification

The active score has eight factors and totals 100 points. The former
"anomaly authenticity and risk quality" factor is removed from the raw score;
manipulation checks and data-quality gates remain separate eligibility controls.

| Factor | Weight |
|---|---:|
| Multi-window volume anomaly | 14 |
| Price move and relative strength | 10 |
| Contract open-interest change | 12 |
| Aggressive buy/sell flow | 13 |
| Order-book depth and spread | 10 |
| Volatility and breakout structure | 12 |
| MA20/MA50 price deviation | 10 |
| Three-day same-window USDT quote-volume expansion | 19 |
| **Total** | **100** |

For factor 8, score MA20 and MA50 independently using the 10/8/6/4/2/0
distance bands (at most 0.5%, 0.5–1%, 1–2%, 2–3%, 3–5%, and above 5%),
then take their arithmetic mean.

For factor 9, compare the latest completed one-hour quote volume (12 completed
5m candles) with the average of the three completed one-hour windows at the
same UTC time on the prior three days. The ratio R receives zero at or below
1x, increases linearly as 19*(R-1)/2 between 1x and 3x, and is capped at 19
for R at or above 3x. No additional deduction applies below 1x. The input
requires 876 consecutive completed 5m candles and Binance quote-asset volume;
missing or invalid history makes this factor unavailable rather than zero.

Data-quality deductions remain separate from the 100-point raw score and are
capped at 30 points. Missing/stale source data must not be silently zero-filled
or have its weight redistributed. Final rank eligibility is controlled
separately from the score.
