# Binance TradFi USDC equity perpetual market-data support

## Scope

Binance's 2026-12-21 official notice announced six USDⓈ-M perpetual contracts for admission on 2026-12-23: INTCUSDC, MUUSDC, NVDAUSDC, SKHYUSDC, SPCXUSDC and KORUUSDC. The notice identifies INTC, MU, NVDA, SKHY and SPCX as individual equity underlyings; KORU is an ETF and is excluded from the individual-stock universe.

Official source: https://www.binance.com/en/support/announcement/detail/0e19c1abd2b744f08b6be784a6484dc8

This code change extends public-data discovery and streaming to both USDT- and USDC-settled individual-equity perpetual candidates. It does not enable trading.

## Discovery and market data

- Discover candidates dynamically from the full public USD-M `/fapi/v1/exchangeInfo` response; do not hardcode the six announced symbols as the live universe.
- Require `contractType` to be perpetual, explicit equity metadata and non-excluded subtype, non-empty filters, `quoteAsset == marginAsset == settlementAsset`, and an exact USDT/USDC symbol suffix match.
- Preserve the older USDT-only discovery and collector APIs for compatibility.
- The generic read-only REST probe collects premium index, best bid/ask, depth, aggregate trades, funding history and klines for each discovered candidate.
- The WebSocket subscription planner accepts USDT and USDC symbols only when supplied through the explicit catalog allowlist. It continues to require the USD-M event type and validated mark/book/depth/session data.
- Every report retains settlement currency per symbol and sets `fx_conversion_performed=false`, `automatic_trading_allowed=false`, and `paper_only=true`.

## Capital and risk boundary

The unified simulated account still starts with 200 USDT. USDC is not treated as equal to USDT and is never silently added to the USDT balance.

The existing settlement-currency guard keeps balances and reservations segregated by currency. A USDC-settled contract requires separately recorded USDC margin and settlement balances; a 200 USDT-only balance must be rejected. No automatic conversion, transfer, parity assumption, or cross-currency aggregation is permitted.

This feature is market-data discovery only. Before any USDC contract could enter even paper execution, the project must separately implement and test explicit simulated FX conversion, currency-specific cash accounting, fees, margin reservations, settlement, funding, reconciliation and unified portfolio risk. Product eligibility must also be verified from the user's Binance account and current applicable terms; IP location or network workarounds are not eligibility evidence.

## Trading remains disabled

- No private API, account endpoint, credential, order endpoint or exchange-side action is used.
- Binance's maximum leverage is not the project's leverage policy. Existing project risk caps and stop-loss requirements remain authoritative.
- The current live classifier is still marked candidate-only until sanitized live exchangeInfo values and product taxonomy are captured and reviewed.
- HTTP 451 or any regional restriction is recorded as blocked. No alternate endpoint, proxy, VPN, or regional workaround is attempted.
- No symbol is automatically enabled for trading by catalog discovery or successful market-data collection.
