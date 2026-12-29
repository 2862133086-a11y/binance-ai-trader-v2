# V3 Candidate Universe and CoinGecko Market-Cap Gate

The V3 research cycle uses Binance public data to discover a bounded candidate list, then applies the global market-cap exclusion before any per-symbol market-data collection.

## Binance liquidity prefilter

1. Read official USD-M `exchangeInfo` metadata.
2. Keep only explicitly verified `TRADING`, `PERPETUAL`, `USDT)-quoted contracts with a `COIN)-underlying type and a valid base asset.
3. Read Binance 24-hour USDT quote-volume statistics, exclude BTC/ETH benchmark symbols, sort descending by quote volume, and cap the candidate list at 20.

## CoinGecko global market-cap gate

- Source: CoinGecko Demo API `/coins/markets`, with `vs_currency=usd`, `order=market_cap_desc`, `per_page=250`, `page=1`.
- The request is read-only and uses the `COINGECKO_DEMO_API_KEY` environment variable. Do not commit the key. The official Demo API documentation describes the `/coins/markets` endpoint and its pagination. See [CoinGecko endpoint documentation](https://docs.coingecko.com/demo/reference/coins-markets).
- A validated snapshot must contain every rank from 1 through 10, unique IDs/ranks, positive market caps, and valid per-coin `last_updated` timestamps. Every Top-10 data timestamp and the fetch timestamp must be no more than 24 hours old; future timestamps beyond five minutes are rejected.
- The normalized snapshot is cached in `data/coingecko_global_market_cap_top250.json` by default. The cache is atomically replaced and reused until it reaches 24 hours old. Override the path with `COINGECKO_MARKET_CAP_CACHE_PATH`.
- The Binance `base_asset` is matched exactly, case-insensitively after normalization, to CoinGecko market symbols. Every Binance USDT contract with a base symbol found in the global Top 10 is excluded before collection. This conservative symbol match may exclude a different asset with a colliding ticker; it never chooses one ambiguous CoinGecko ID as verified.
- If a candidate has exactly one matching CoinGecko ID in the returned market list, its rank and ID are attached as verified metadata. If there are multiple matches or no match in the returned top-250 list, the candidate may still be collected for research, but its market-cap mapping is marked `ambiguous` or `unmapped` and it is not eligible for scoring.
- If the CoinGecko API key is missing, the API request fails, the snapshot is incomplete/stale/malformed, or the Top-10 set cannot be validated, the gate fails closed and no candidate collection occurs for that cycle.

## Safety boundary

The CoinGecko gate is now evaluated before V3 collection. This does **not** enable scoring or ranking in the research pipeline: `scoring_allowed=false`, `ranking_enabled=false`, and `trading_enabled=false` remain explicit. The V3 scorer remains research-only, and V2.2 is unchanged. No production scanner, alerts, execution path, or VPS deployment is connected by this change.
