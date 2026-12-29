# V3 Research Collection Cycle

`run_v3_research_collection_cycle()` connects the Binance public candidate prefilter to the bounded V3 collector:

1. Discover up to 20 verified USDT perpetual COIN-underlying contracts using Binance exchange metadata and 24h quote volume.
2. Validate the candidate records and preserve the explicit market-cap safety flags.
3. Pass the symbol list to the existing sequential collector.
4. Return per-symbol adapter results, quality-gate outcomes and assembled metrics.

The caller must provide a collector whose depth WebSocket is already running and subscribed to the selected symbols. This function does not start threads, schedule repeated cycles, persist results, or manage reconnects.

**It deliberately does not invoke the V3 scorer.** Binance 24h quote-volume prefiltering is not a substitute for the required global market-cap Top-10 exclusion. Until the market-cap source and base-asset mapping are explicitly approved and validated, `scoring_allowed=false`, `ranking_enabled=false`, and `trading_enabled=false`.
