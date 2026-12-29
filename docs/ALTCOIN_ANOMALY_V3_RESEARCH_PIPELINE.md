# V3 Research Collection Cycle

`run_v3_research_collection_cycle()` connects Binance public candidate discovery, the approved CoinGecko market-cap gate, and the bounded V3 collector:

1. Discover up to 20 verified USDT perpetual COIN-underlying contracts using Binance exchange metadata and 24h quote volume.
2. Fetch or reuse a CoinGecko USD market-cap snapshot covering the top 250 coins.
3. Validate all global Top-10 ranks, positive market caps, per-coin update timestamps, and the 24-hour freshness boundary.
4. Exclude every Binance candidate whose base-asset symbol matches a CoinGecko global Top-10 symbol.
5. Attach CoinGecko ID/rank metadata when the Binance base symbol has exactly one match in the returned market list. Ambiguous or unmapped assets may be collected for research but are explicitly not scoring-eligible.
6. Pass only non-Top-10 symbols to the sequential V3 collector and return per-symbol adapter results, quality-gate outcomes, and assembled metrics.

## CoinGecko configuration

- Set `COINGECKO_DEMO_API_KEY` in the runtime environment. No API key is committed to the repository.
- The endpoint is `/coins/markets` with USD currency, market-cap-descending order, and 250 records per page.
- The default atomic disk cache is `data/coingecko_global_market_cap_top250.json`; override it with `COINGECKO_MARKET_CAP_CACHE_PATH`.
- A missing key, API error, malformed/incomplete Top-10 snapshot, stale/future data, or invalid candidate-to-base-asset relationship fails closed before collection.

## Runtime ownership and safety

The caller must provide a collector whose depth WebSocket is already running and subscribed to the selected symbols. This function does not start threads, schedule repeated cycles, or manage reconnects.

**It deliberately does not invoke the V3 scorer.** The market-cap exclusion is now evaluated, but `scoring_allowed=false`, `ranking_enabled=false`, and `trading_enabled=false` remain explicit. This integration does not connect the production scanner, alerts, or execution path. V2.2 is unchanged.
