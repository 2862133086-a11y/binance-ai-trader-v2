# Altcoin anomaly scoring V3.0 (research specification)

Status: first isolated scorer implementation; research-only; not connected to the production scanner, ranking, alerting, or execution path.

## Universe exclusion: global market-cap top 10

- Exclude assets ranked 1–10 by global market capitalization before V3.0 scoring; excluded assets receive no core score, auxiliary score, total score, or ranking eligibility.
- Rank source: CoinGecko global market-cap ranking (USD), refreshed at least daily. The rank timestamp must be no more than 24 hours old and must not be materially future-dated.
- If the rank is missing, stale, malformed, or cannot be verified, fail closed: do not score or rank the asset until the universe check is available.
- Apply the exclusion to the underlying asset, not merely a specific USDT contract symbol, so all supported contracts for that asset are excluded together.
- This is a V3.0 universe rule; it does not modify V2.2.

## Timeframe contract

- 15m closed candles are the primary source for all five core scoring groups.
- 5m closed candles are auxiliary inputs for short-term flow/structure and multi-timeframe confirmation.
- 1h closed candles are auxiliary inputs for trend and the one-hour OI/price context.
- Never score an open candle. The data adapter must validate close timestamps and candle completeness before calling the scorer.
- Same-UTC-slot volume compares the current closed 15m slot with the matching 15m slot on each of the previous three UTC calendar days. It requires exactly three valid historical observations; no missing day is treated as zero.

## Core score (100 points)

| Group | Component | Max | Formula / threshold |
|---|---|---:|---|
| Volume anomaly | Same UTC slot quote-volume expansion | 15 | R = current 15m USDT quote volume / mean of the matching slot on the prior 3 UTC days. 0 at R<=1; linear to 15 at R>=4. |
| Volume anomaly | Recent quote-volume expansion | 10 | Current 15m quote volume / median of prior 20 closed 15m candles. 0 at R<=1; linear to 10 at R>=4. |
| Taker flow | Buy-ratio imbalance | 10 | 10 * clamp(abs(taker-buy ratio - 0.5)/0.20, 0, 1). |
| Taker flow | Net-flow magnitude | 10 | abs(2*taker-buy quote volume - total quote volume) / median quote volume of prior 20 closed 15m candles; linear from 0 to 1. |
| Taker flow | Directional persistence | 5 | 1.25 per each of the last 4 closed 15m bars with effective imbalance in the current net-flow direction (buy ratio >=0.55 for buy flow; <=0.45 for sell flow). |
| OI | OI growth | 10 | 0 at <=0%; linear to 10 at +5%; capped at 10. |
| OI | OI/price alignment | 5 | 5 when non-flat OI and price changes have the same sign; 2.5 if either is near-flat (absolute change <0.05%); otherwise 0. |
| OI | OI persistence | 5 | 1.25 per positive OI change among the last 4 15m intervals. |
| Price / breakout | 15m momentum | 8 | Linear on absolute cumulative price change across the latest 4 closed 15m candles (1h) from 0% to 4%. |
| Price / breakout | Relative strength | 6 | Linear on mean(abs(relative strength vs BTC), abs(relative strength vs ETH)) from 0% to 3%. |
| Price / breakout | Breakout confirmation | 6 | Zero unless a closed 15m candle closes beyond the prior 20 closed 15m candle high/low; then linear on absolute breakout distance from 0% to 1%. |
| Order book | Depth imbalance | 4 | 4 * clamp(abs(validated bid/ask imbalance)/0.5, 0, 1), where imbalance is bounded [-1,1]. |
| Order book | Spread | 3 | <=2 bps: 3; <=5: 2; <=10: 1; >10: 0. |
| Order book | Market impact | 3 | Simulate a fixed 1,000 USDT marketable buy and a fixed 1,000 USDT marketable sell against validated order-book depth; use the worse of the two resulting slippages. <=5 bps: 3; <=10: 2; <=25: 1; >25: 0. If either side cannot fill the full notional within the validated depth snapshot, mark the metric unavailable and fail the data-quality gate; do not treat partial depth as a zero-impact fill. |

## Auxiliary score (20 points)

| Component | Max | Formula |
|---|---:|---|
| MA trend | 5 | MA20/MA50 order aligned: 2; slopes aligned: 1.5; close on trend side: 1.5. Apply symmetrically to up/down trends. |
| Volatility health | 4 | Realized-volatility ratio vs trailing 12h baseline: 1.5x–3x: 4; 0.8x–1.5x or >3x–5x: 2; otherwise 0. |
| Multi-timeframe confluence | 4 | 5m/15m/1h same non-neutral direction: 4; at least two known directions agree: 2; otherwise 0. |
| Funding health | 3 | Absolute funding rate <=0.01%: 3; <=0.03%: 2; <=0.05%: 1; higher: 0. |
| BTC environment | 4 | BTC trend agrees with target direction: 4; BTC or target direction neutral: 2; opposing: 0. |

## Implemented auxiliary adapter contracts

The following definitions describe the isolated research adapters. Each adapter consumes caller-supplied public market data and returns normalized metrics; adapters do not fetch data or place orders.

- **MA trend:** 51 consecutive closed 1h candles. Calculate MA20 and MA50; compare each current rolling average with its value one hour earlier for slope direction. Emit `ma_aligned`, `ma_slopes_aligned`, and `price_on_trend_side` for the supplied target direction.
- **Volatility health:** 53 consecutive closed 15m candles provide 52 log returns. Current 1h realized volatility is the square root of the sum of squared latest four 15m log returns. Baseline is the median of the 12 immediately preceding, non-overlapping 1h realized-volatility windows (four returns per window). Emit current RV divided by that median as `volatility_ratio`. A zero baseline or incomplete history fails closed.
- **Multi-timeframe confluence:** For each of 5m, 15m and 1h, use the latest four consecutive closed candles. Calculate close-to-close percentage movement from the first to last close. Movement >= +0.05% is `up`, <= -0.05% is `down`, and values between are `neutral`. Emit `trend_5m`, `trend_15m`, `trend_1h`.
- **Target direction:** The target asset's latest 1h return is classified with the same +/-0.05% neutral band and emitted as `target_direction`.
- **BTC environment:** Use four consecutive closed BTC 1h candles and classify the close-to-close movement from the first to last close with the same +/-0.05% neutral band. Emit `btc_trend`.
- **Funding health:** Normalize Binance USD-M premium-index `lastFundingRate` to `funding_rate` (decimal fraction, not percentage points). Require a matching symbol and a snapshot no more than five minutes old; reject malformed or materially future-dated timestamps. Preserve the funding-rate sign.

These windows and thresholds are explicit adapter contracts, not claims of predictive performance. They remain subject to historical and out-of-sample validation.

## Admission and grade

Core admission is independent of auxiliary points:
- Core <50: excluded.
- 50–64.99: watchlist.
- 65–74.99: ranked candidate.
- >=75: priority observation.

Final display score is core + auxiliary, maximum 120:
- 105–120: very strong anomaly.
- 90–104.99: strong anomaly.
- 75–89.99: medium anomaly.
- 60–74.99: weak anomaly.
- 0–59.99: no significant anomaly.

A missing core input makes the score incomplete; it is never silently converted to zero or redistributed to other components. Missing auxiliary inputs also prevent a complete final score. A separate data-quality gate must pass before ranking eligibility can be true. Hard risk/liquidity exclusions are never offset by auxiliary points.

## Normalized scorer input contract

The pure scorer accepts a normalized metrics dictionary plus a verified CoinGecko `market_cap_rank`, `market_cap_as_of_ms`, and evaluation `now_ms`. Ranks 1–10 are rejected before score calculation; missing or stale rank data fails closed. The isolated V3 research pipeline now obtains a daily-cached CoinGecko USD top-250 market snapshot, validates all Top-10 ranks and per-coin update timestamps, and maps Binance base assets to CoinGecko IDs by exact symbol. A unique mapping in the returned market list carries a verified rank; ambiguous or unmapped candidates remain collection-only and are not scoring-eligible. The Demo API key is read from `COINGECKO_DEMO_API_KEY`; the cache defaults to `data/coingecko_global_market_cap_top250.json`. This integration does not enable scorer invocation, production ranking, alerts, or trading.

Order-book impact input contract: `max_side_impact_bps` must be the larger slippage from two independent simulations, each for exactly 1,000 USDT notional (one marketable buy and one marketable sell). The full 1,000 USDT must be fillable from the validated snapshot; otherwise the impact input is unavailable and the data-quality gate must fail. The scorer consumes the already-calculated worst-side basis-point value and does not simulate the book itself.

The normalized metrics dictionary contains:
- `same_utc_slot_quote_volume_ratio`, `quote_volume_vs_median_ratio`
- `taker_buy_ratio`, `taker_net_flow_quote_usdt`, `baseline_quote_volume_median_usdt`, `taker_buy_ratio_last_4`
- `oi_change_1h_percent`, `oi_change_last_4_percent`, `price_change_1h_percent`, `price_change_4x15m_percent`
- `relative_strength_vs_btc_percent`, `relative_strength_vs_eth_percent`
- `breakout_confirmed`, `breakout_percent`
- `order_book_imbalance`, `spread_bps`, `max_side_impact_bps`
- `ma_aligned`, `ma_slopes_aligned`, `price_on_trend_side`, `volatility_ratio`
- `trend_5m`, `trend_15m`, `trend_1h`, `funding_rate`, `btc_trend`, `target_direction`

The first implementation intentionally contains no network access and no scanner integration. Data adapters, timestamp/closed-candle validation, historical slot aggregation, OI persistence collection, order-book history/cancel-rate analysis, and parallel V2.2/V3.0 evaluation are follow-up implementation stages. Static order-book snapshots alone cannot establish spoofing or cancellation behavior.

## Safety

This module is research-only. It does not submit orders, use account credentials, alter V2.2 scores, or enable live trading. It must not be promoted to production ranking until source adapters, data-quality hard gates, tests, historical backtests, and out-of-sample evaluation pass.
