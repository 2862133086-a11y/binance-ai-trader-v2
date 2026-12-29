# V3 Candidate Universe Prefilter

`discover_v3_candidate_universe()` creates a bounded prefilter from two Binance public endpoints:

1. Official USD-M `exchangeInfo` metadata: only records explicitly verified as `TRADING`, `PERPETUAL`, `USDT)-quoted, `COIN)-underlying contracts are eligible.
2. USD-M 24-hour ticker statistics: eligible contracts are sorted by 24-hour USDT quote volume, with an optional minimum quote-volume threshold.

BTCUSDT and ETHUSDT are excluded from the altcoin candidate list because they are benchmark inputs. The result is capped at 20 symbols and fails closed on missing/stale exchange metadata, malformed ticker records, duplicate symbols, or an overlong collection window.

## Important boundary

This is only a liquidity/universe prefilter. It is **not** the approved global market-cap exclusion. The result explicitly sets:

- `market_cap_filter_status = "not_evaluated"`
- `market_cap_exclusion_required_before_scoring = true`
- `scoring_allowed = false`

The CoinGecko global market-cap Top-10 source and Binance base-asset-to-CoinGecko mapping remain unimplemented pending explicit approval. This module must not be treated as permission to score or rank candidates. It does not connect to the production scanner, alerts, or trading execution.
