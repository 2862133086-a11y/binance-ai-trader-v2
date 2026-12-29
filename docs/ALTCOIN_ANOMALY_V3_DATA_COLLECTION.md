# V3 Binance Public Data Collection Contract

## Scope

`backend.market_data.binance_v3_collector.V3BinancePublicCollector` is a read-only orchestration layer for the isolated V3 research pipeline. It calls the existing normalized adapters, then runs the V3 data-quality gate and metric assembler.

It does **not** calculate a score, rank a universe, persist observations, emit alerts, connect to the V2.2 scanner, or place orders. Results are marked `research_only=true`, `ranking_enabled=false`, and `trading_enabled=false`.

## Required public data windows

Each symbol collection uses bounded, exact windows:

| Data | Symbol(s) | Window |
|---|---|---:|
| Primary candles | Target | 384 × 15m |
| MTF candles | Target | 4 × 5m; reused 15m/1h windows |
| MA/trend candles | Target | 51 × 1h |
| Relative-strength benchmarks | BTCUSDT, ETHUSDT | 5 × 15m each |
| BTC environment | BTCUSDT | 4 × 1h |
| Open interest | Target | 5 × 15m observations |
| Funding | Target | One current USD-M premium-index snapshot |
| Order book | Target | Fresh synchronized USD-M diff-depth local book |

Kline windows end at the most recently fully closed candle. The collector verifies exact symbol, interval, count and returned list length; provider-side pagination and continuity validation remain mandatory. If the request crosses a candle boundary while collection is running, downstream adapters reject stale or misaligned windows rather than silently shifting them.

The target 384-bar 15m window is shared by same-UTC-slot volume, taker flow, price, and realized-volatility adapters. This avoids redundant requests for overlapping histories.

## Order-book provenance

The collector requires a running `BinanceFuturesDepthWebSocket` instance whose local book is synchronized from the public REST snapshot plus contiguous diff-depth events. It uses the most recent exchange depth-event timestamp and a local receive timestamp.

A bare REST `/fapi/v1/depth` snapshot has a sequence ID but no exchange event timestamp. The collector therefore does not invent an exchange timestamp for a REST-only snapshot. Missing, stale, unsynchronized, or wrong-symbol books fail closed. The application owns the WebSocket thread lifecycle and reconnect policy.

## Request budget and operational constraints

A complete symbol collection makes six bounded Kline range calls, one OI history call, and one premium-index call. The order-book stream is maintained separately and should be shared/reused rather than opened per collection cycle. The existing shared REST request budget and bounded retry/circuit-breaker behavior are used by the public providers.

This collector is intended to be called only after the candidate universe has already been narrowed by an independently validated public contract list and any approved universe exclusions. It does not fetch all symbols itself and must not be scheduled naïvely across every listed contract without a global request budget and concurrency cap.

## Data quality and provenance

The collector sets per-adapter source attestations only after the relevant public provider response passes symbol/interval/count or synchronized-book checks. The independent quality gate then checks adapter status, timestamps, freshness, closed-candle metadata, funding source/unit, and the fixed 1,000 USDT impact notional.

These attestations document the collector path; they are not cryptographic proof against a compromised runtime. A failed source check, missing observation, stale timestamp, or incomplete adapter prevents a ready result. No missing value is imputed.

## Explicitly not implemented

- CoinGecko global market-cap Top-10 exclusion or base-asset ID mapping. That source still requires explicit user approval.
- Universe discovery/scheduling, global concurrency coordination, persistence, backfill jobs, and long-running collector runtime.
- Scoring/ranking/alerts or integration with production scanner paths.
- Historical backtest, out-of-sample calibration, or paper-observation validation.

Until those stages are separately implemented, reviewed and approved, V3 remains research-only and V2.2 production behavior is unchanged.
