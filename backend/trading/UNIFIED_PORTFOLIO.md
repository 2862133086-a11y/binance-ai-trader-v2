# Unified crypto and Binance equity-perpetual paper portfolio

## Status and hard boundary

This document defines the required architecture; it is not evidence that the ledger or equity execution engine is already implemented or accepted. The system remains paper-only. Do not connect a broker, submit live orders, or use real funds.

## Exactly two Binance asset classes, one account, one portfolio

The only supported top-level trading asset classes are (1) cryptocurrencies traded on Binance and (2) individual-stock perpetual contracts officially listed and currently tradable on Binance. Funding-rate arbitrage is a strategy within the crypto asset class, not a third asset class or a separate account. No third asset class or other venue is in scope. bStocks, stock spot, ETFs, indices, commodities, FX, Pre-IPO and unlisted products are excluded.

- There is exactly one paper account identity and one consolidated portfolio NAV.
- Cryptocurrencies (including directional/spot/perpetual strategies and funding-rate arbitrage) and currently listed Binance TradFi individual-stock perpetuals are the only two asset classes inside that account, not separate accounts.
- The initial simulated capital remains exactly 200 USDT. Do not create a second USD-funded equity account or fabricate additional starting capital.
- Positions, orders, fills, fees and execution state must carry an explicit `asset_class` (`crypto` or `us_equity_perp`), Binance symbol, underlying stock ticker where applicable, USDT settlement currency and market-specific metadata.
- Market-specific execution engines and rule sets remain separate; the account, capital pool, NAV, drawdown and portfolio risk budget remain shared.

## Single USDT-denominated cash ledger

- The initial simulated capital is 200 USDT. Both supported asset classes use the Binance account's USDT-denominated simulated cash ledger.
- Stock perpetual contracts are USDT-settled; do not create USD cash, an FX conversion workflow, or a separate equity account for them.
- Any future non-USDT crypto collateral or quote-currency support must be explicitly scoped, priced, fee-bearing, auditable and tested before use; never silently treat different currencies as equal.
- All reservations, releases, settlements and fees must be atomic against the same account version so crypto and equity-perpetual workers cannot spend the same cash concurrently.
- Paper fills consume reserved cash through an atomic, idempotent settlement event. Both ledger event IDs and simulator fill IDs are unique; replaying a fill cannot debit the portfolio twice. Partial fills reduce the reservation remainder, and unused cash is released on cancellation/expiry.

## Shared portfolio controls

- One account-level equity, available buying power, realized/unrealized P&L, drawdown, loss limits and audit trail.
- One shared portfolio risk budget with asset-class sub-budgets and concentration/correlation controls.
- Capital allocation between asset classes must go through a guarded reservation/allocation API; strategies may not mutate cash balances directly.
- Every position and pending order contributes to consolidated exposure and worst-case risk, including cross-market correlated positions.
- Account-level kill switch, pause state, bankruptcy state and recovery checks apply across both asset classes.

## Funding-rate arbitrage is a crypto strategy

- Funding-rate arbitrage remains in scope as a Binance crypto strategy. It must share the same unified 200 USDT account, NAV, available cash, reservations, fees, funding settlements, drawdown limits, risk budget, kill switch and pause state as all other crypto and equity-perpetual strategies.
- Any legacy isolated arbitrage ledger/runtime is research-only and must not function as a second spendable account or carry separately allocated principal/NAV. Its positions and events must be migrated/represented as strategy-tagged sub-ledger events inside the unified account.
- Arbitrage must not bypass the global risk engine, asset-class exposure limits, order/fill idempotency, loss controls or the user's prohibition on martingale and loss-recovery sizing.

## Market-specific separation

Crypto and Binance equity perpetuals retain their own contract metadata, precision, tick/quantity rules, trading-session and off-hours pricing behavior, funding schedule, fees, margin tiers, mark/index price rules, liquidation model, order types, fill simulation and risk checks. A shared account must not cause market rules to be mixed.

Binance equity-perpetual paper orders remain disabled until the unified ledger, atomic reservations, contract metadata discovery, TradFi mark/index/off-hours pricing, funding settlement, margin tiers, maintenance margin, liquidation and gap-risk models, fill/fee simulator and recovery tests are implemented and accepted. Both long and short exposure use the same derivatives margin/risk engine; no stock-borrow model is substituted.

## Acceptance criteria

1. One account ID and one NAV across both asset classes; no second equity account or duplicate principal.
2. Initial ledger contains 200 USDT and no fabricated USD balance.
3. All supported products settle against the single USDT-denominated simulated ledger.
4. Concurrent crypto/equity reservations cannot overdraw or double-spend shared cash.
5. Asset-class tagging is mandatory and market-specific execution rules remain isolated.
6. Consolidated P&L, drawdown, buying power and risk include both markets and USDT-denominated marks.
7. Restart, crash, duplicate-event, stale-FX, insufficient-cash and concurrent-allocation tests pass.
8. All tests use local simulated funds; no broker/trading API or live order path is introduced.


## Binance listed US-equity perpetual scope

- bStocks are explicitly out of scope. The only equity instruments in scope are individual-stock perpetual contracts that Binance has officially launched and currently marks as tradable in the user's eligible Binance Futures/TradFi product catalog.
- Exclude unlaunched contracts, Pre-IPO contracts, tokenized-stock spot products, stock spot/brokerage products, ETF/index/commodity/FX contracts, and any other product that is not an officially listed individual-stock perpetual, unless the user changes scope.
- Model these as Binance TradFi equity perpetual derivatives, not ownership of the underlying shares. Suggested identifiers: asset_class=us_equity_perp and instrument_type=binance_tradfi_equity_perpetual. Store the Binance symbol, underlying issuer/ticker, settlement asset, contract metadata version, funding schedule, price filters, trading status, index/mark price sources and regional eligibility state.
- Discover and refresh the eligible symbol universe from Binance's official TradFi product catalog and supported official API metadata. Historical launch announcements are examples, not a complete live whitelist. Never infer that an old symbol remains tradable; unknown, suspended, delisted, inaccessible or incomplete instruments fail closed.
- Do not use the bStocks connector, Binance Stocks /sapi/v1/equity/* endpoints, Alpaca stock quotes, or ordinary equity reference prices as substitutes for Binance TradFi perpetual market data.
- Model Binance-specific index/mark pricing, off-hours EWMA/price limits, funding settlements, fees, tick/quantity/notional filters, liquidity, price bands, margin tiers, maintenance margin, liquidation and gap risk. If any contract-specific rule is unknown, block risk-increasing simulated orders.
- Equity-perpetual collateral and P&L settle in USDT as specified by the contract; post every margin reservation, fill, fee, funding payment, realized/unrealized P&L and release into the single unified account ledger. Do not create a second equity account or fabricate USD cash.
- Preserve the user's maximum 3x simulated leverage ceiling for equity perps; 3x is a hard cap, not a target. Actual leverage is lower or zero when stop distance, volatility, liquidity, margin coverage, liquidation stress or portfolio risk budget requires it.
- Keep equity perps mutually exclusive with altcoin exposure at the unified-account transaction/locking layer. All assets share one account NAV, capital pool, drawdown controls, pause state and portfolio risk budget.
- Structural stops remain based on confirmed support/resistance, with ATR only as an outside buffer. Include funding, fees, slippage and off-hours gaps in risk sizing. Keep automatic equity-perpetual paper execution disabled until the full contract-specific margin/liquidation and execution model is implemented and accepted.
- The project remains paper-only: public market data and contract metadata may be read, but no real Binance private-account connection, trading permission API key, live order, or real-fund transfer is allowed. Product availability must be checked against the account's verified location and applicable rules; do not implement location masking or eligibility evasion.
- Legacy Alpaca adapter code may remain as a separate historical research adapter, but it is not a source for Binance equity-perpetual prices, index prices or mark prices.
