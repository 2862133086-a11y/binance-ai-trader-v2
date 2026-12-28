# Binance altcoin anomaly score V2.2 (research-only)

V2.2 is the only active altcoin ranking and alert score. The previous seven-factor score is retired from ranking. Legacy stage labels may remain as descriptive metadata, but they cannot generate a V2.2 score or alert.

| Factor | Weight | Initial scoring calibration |
|---|---:|---|
| Multi-window volume anomaly | 14 | 7 points each for recent 1h/5m volume ratio and rolling 24h volume ratio; each reaches cap at 5x |
| Price move and relative strength | 10 | 5 points for absolute 1h price move (20% cap); 5 for cross-sectional strength vs the scanned COIN-USDT universe (10 percentage-point cap) |
| Contract open-interest change | 12 | Absolute OI change; 20% reaches cap |
| Aggressive buy/sell flow | 13 | Taker-buy share deviation from 50%; 25 percentage points reaches cap |
| Order-book depth and spread | 10 | 5 points each; absolute depth change 50% and spread change 100% reach their caps |
| Volatility and breakout structure | 12 | 6 points for realized-volatility expansion (3x baseline); 6 for breakout/breakdown beyond the prior 48 closed 5m candle range (3% cap) |
| MA20/MA50 price deviation | 10 | Score each MA independently using the exact 10/8/6/4/2/0 bands; final factor score is their arithmetic mean |
| Three-day same-window USDT quote-volume expansion | 19 | R<=1: 0; 1<R<3: 19*(R-1)/2; R>=3: 19 |
| **Total** | **100** | |

## Input and time-window contract

- Price, volatility, volume, MA20/MA50, taker flow and breakout features use closed 5-minute candles only.
- The one-hour price move uses the latest 12 closed 5-minute candles.
- MA20 direction compares the current MA20 with the MA20 calculated from the 20 closed candles ending 12 bars earlier. Direction is independent from score and latest candle direction.
- The 24h volume comparison uses the latest 24 completed hourly candles versus the preceding 24 completed hourly candles.
- The three-day quote-volume factor compares the latest completed one-hour window (12 completed 5m candles) with the average of the three completed one-hour windows at the same UTC time on the prior three days.
- Binance Kline quote-asset volume (field index 7) is used for USDT notional; base-asset volume is not a substitute. At least 876 consecutive closed 5m candles are required for this factor.
- Relative strength is the candidate's one-hour price move minus the median one-hour move of the selected COIN-USDT scan universe. If the universe baseline is unavailable, that sub-factor receives no points and a separate data-quality deduction applies; the remaining factor weights are not increased.

## Missing data and freshness

Critical factor inputs and all four source timestamps are required for ranking. Missing critical data, stale/future critical sources or invalid critical observations cancel ranking. Non-critical missing/invalid sub-factors contribute zero within their fixed factor weight and incur a transparent separate data-quality deduction; no other factor is reweighted.

Freshness limits: price/volume and three-day quote-volume windows 10 minutes; open interest 15 minutes; order book 90 seconds. Observations more than 60 seconds in the future are rejected.

The three-day quote-volume factor has no below-baseline deduction: R<=1 contributes zero points, not a penalty. The score itself is not a probability forecast.

## Data quality and eligibility

The raw anomaly score remains 0–100. The final score is
max(0, raw_score - data_quality_deduction); the deduction is capped at 30
and never changes the eight factor weights.

| Data-quality issue | Deduction |
|---|---:|
| One non-core metric slightly delayed | 2 |
| One metric incomplete | 3 |
| Multiple metrics delayed | 5 |
| One critical metric/source missing | 8 |
| Multiple critical metrics/sources missing | 12 |
| Obvious market-data anomaly or critical source stale/invalid | 15 |
| Severe trade-data / Kline inconsistency | 20 |
| Data source cannot be verified | 20 |
| Suspected price/volume manipulation | 20–30 |

The same root issue is counted once; total deductions never exceed 30. Real
market sell pressure is a market signal, not a data-quality defect.

The final-score grade is S (90–100), A (80–89), B (70–79), C (60–69), or
D (below 60). This overall grade is distinct from the data-quality grade.

Quality grades: A means complete, fresh and reliable (normal ranking); B means
a slight delay or one non-core omission (eligible); C means multiple non-core
incompletions (eligible with lower confidence); D means abnormal or critical
data unavailable (excluded from ranking). Missing real-time price or quote
volume, or a critical market-source anomaly, cancels ranking until data recovers.
Liquidity quality is displayed separately from anomaly strength.

## Safety and validation

The scanner is public-market-data research only. It does not submit exchange orders, invoke TradingEngine, or change Paper/Live settings. High scores are not automatic trade instructions.

Thresholds are an initial calibration profile, not evidence of predictive performance. Historical backtests and out-of-sample validation must measure Top-3/5/10 hit rates, fees/slippage, MAE and probability calibration before any decision-use. Forecast probabilities must not be displayed until independently calibrated.
