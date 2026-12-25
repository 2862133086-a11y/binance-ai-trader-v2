# US equities market data adapter

The first US-equity data adapter uses Alpaca **Market Data API only**. It only
connects to `data.alpaca.markets` and `stream.data.alpaca.markets`; it does
not call `api.alpaca.markets`, `paper-api.alpaca.markets`, any broker endpoint,
or any order-placement endpoint.

## Configuration

Set these server-side environment variables (never in the browser or Git):

- `ALPACA_API_KEY`
- `ALPACA_SECRET_KEY`
- `ALPACA_STOCK_FEED=iex` (default; `sip` or `delayed_sip` only when entitled)

The free IEX feed is one exchange's data, not the consolidated US market. Alpaca
documents the IEX stream as its free feed and SIP as consolidated all-exchange
coverage requiring the applicable subscription. Do not treat IEX volume or quote
depth as total US market liquidity. The free plan has a 30-symbol real-time
trades/quotes subscription limit; use a conservative initial watchlist.

## Initial watchlist proposal

Start with liquid broad-market and cross-asset proxies: SPY, QQQ, DIA, IWM,
TLT, GLD, USO, XLF, XLK, NVDA, AAPL, MSFT, AMZN, META, and TSLA. These are
market-observation candidates, not investment recommendations or an approved
trading universe. ETF trading hours and corporate actions still require
validation before automated paper execution.

## Data contract and safety

REST bars and latest trades/quotes are normalized with the exchange timestamp,
local receive timestamp, feed source, and `asset_class=us_equity`. A reconnecting
WebSocket client class is implemented for trade/quote/minute-bar events, but it
is not yet started/managed by the FastAPI production service. The current dashboard
uses REST quote snapshots on its existing polling cycle; do not describe this as
an active WebSocket push feed. Invalid, stale, crossed, out-of-order,
or incomplete data must be rejected before strategy use. A paginated bar
response is rejected rather than silently treated as complete.

This adapter is a data-ingestion foundation only. The product requirement is one unified multi-asset paper account, not separate crypto and equity accounts. It must share one account identity, total portfolio equity, available-capital control and risk budget, while tagging positions/orders/fills by asset class. USD and USDT must remain explicit cash sub-balances with auditable simulated FX conversion; never hardcode parity or double-count converted cash. The existing 200 USDT remains the sole initial simulated capital. Equity orders must remain disabled until this shared ledger, US equity market sessions/holidays, halts, corporate actions, settlement, lot sizes, short-sale restrictions/borrow and equity-specific fill/fee models are implemented and tested. No Alpaca brokerage or trading credentials are needed or accepted by this adapter.

## Cross-market research context

`backend.market_data.cross_market_context.compare_synchronized_markets` compares
crypto and US-equity close-to-close log returns only at exactly matching UTC
bar timestamps. It does not forward-fill closed US sessions, interpolate
missing data, or convert IEX volume into a total-market liquidity estimate.
It reports sample coverage, return correlation and realized volatility with
`research_only=true` and `capital_flow_inference=false`. Correlation cannot
establish that capital moved from crypto into equities. The function is not
yet wired into live strategy decisions or the dashboard.


The authenticated dashboard API also exposes a research-only BTCUSDT/SPY
synchronized context using matching closed 5m/15m/1h bars. It excludes an
incomplete latest equity bar and returns insufficient-data rather than
forward-filling when the US market is closed. This is a descriptive monitor,
not a strategy input and not evidence of capital migration.
