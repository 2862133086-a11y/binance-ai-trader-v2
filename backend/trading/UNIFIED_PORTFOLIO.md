# Unified multi-asset paper portfolio

## Status and hard boundary

This document defines the required architecture; it is not evidence that the ledger or equity execution engine is already implemented or accepted. The system remains paper-only. Do not connect a broker, submit live orders, or use real funds.

## One account, one portfolio

- There is exactly one paper account identity and one consolidated portfolio NAV.
- Crypto and US equities are asset classes inside that account, not separate accounts.
- The initial simulated capital remains exactly 200 USDT. Do not create a second USD-funded equity account or fabricate additional starting capital.
- Positions, orders, fills, fees, corporate actions and execution state must carry an explicit `asset_class` (`crypto` or `us_equity`), symbol/instrument identity, quote currency and market-specific metadata.
- Market-specific execution engines and rule sets remain separate; the account, capital pool, NAV, drawdown and portfolio risk budget remain shared.

## Currency cash sub-ledgers and FX

- Maintain currency-denominated cash sub-balances (initially USDT; USD may be created only through an auditable simulated conversion or a separately authorized future capital contribution).
- USD and USDT are not hardcoded as equal and must never be silently netted or double-counted.
- A simulated FX conversion is an immutable ledger event containing a unique event ID, source/destination currencies, debited and credited amounts, observed rate, spread/fee, quote/source timestamp, execution timestamp and resulting balances.
- Conversion must be atomic and idempotent. A repeated event ID cannot create funds twice.
- Portfolio NAV may be displayed in a reporting currency only using timestamped FX marks with explicit valuation source and staleness checks. Missing/stale FX data makes the relevant valuation unavailable and blocks new risk-increasing allocations.
- All reservations, releases, settlements and fees must be atomic against the same account version so crypto and equity workers cannot spend the same cash concurrently.
- Paper fills consume reserved cash through an atomic, idempotent settlement event. Both ledger event IDs and venue/simulator fill IDs are unique; replaying a fill cannot debit the portfolio twice. Partial fills reduce the reservation remainder, and unused cash is released on cancellation/expiry.

## Shared portfolio controls

- One account-level equity, available buying power, realized/unrealized P&L, drawdown, loss limits and audit trail.
- One shared portfolio risk budget with asset-class sub-budgets and concentration/correlation controls.
- Capital allocation between asset classes must go through a guarded reservation/allocation API; strategies may not mutate cash balances directly.
- Every position and pending order contributes to consolidated exposure and worst-case risk, including FX exposure and correlated cross-market positions.
- Account-level kill switch, pause state, bankruptcy state and recovery checks apply across both asset classes.

## Market-specific separation

Crypto and US equities retain separate calendars, price/quantity precision, lot rules, fees, funding/borrow costs, halts, order types, fill simulation, settlement and risk checks. A shared account must not cause market rules to be mixed.

US-equity paper orders remain disabled until the unified multi-currency ledger, atomic reservations, FX valuation, US trading calendar/session handling, corporate actions, buying-power/margin model, stock fill/fee simulator, gap-risk controls and recovery tests are implemented and accepted. Equity short selling remains disabled until borrow availability/cost/recall and applicable short-sale restrictions are modeled.

## Acceptance criteria

1. One account ID and one NAV across both asset classes; no second equity account or duplicate principal.
2. Initial ledger contains 200 USDT and no fabricated USD balance.
3. FX conversions are priced, fee-bearing, auditable, atomic and idempotent.
4. Concurrent crypto/equity reservations cannot overdraw or double-spend shared cash.
5. Asset-class tagging is mandatory and market-specific execution rules remain isolated.
6. Consolidated P&L, drawdown, buying power and risk include both markets and FX marks.
7. Restart, crash, duplicate-event, stale-FX, insufficient-cash and concurrent-allocation tests pass.
8. All tests use local simulated funds; no broker/trading API or live order path is introduced.


## Binance Stocks API integration boundary

- Binance Stocks API is the intended primary venue integration for US equities in this project. Use the documented `/sapi/v1/equity/*` market-data and trading product semantics, while keeping the application strictly paper-only.
- The application may implement read-only access to exchange information, quotes, market streams and other documented market-data endpoints using a server-side API key with read-only permissions. Do not request trading permission for the paper-trading deployment.
- Never call the Binance equity order placement/cancel endpoints, tokenized mint/redeem/conversion endpoints, or any endpoint that can move, reserve, convert or trade real user assets. All paper orders and fills must be generated by the local simulator and settled only in this unified simulated ledger.
- Direct US stocks/ETFs and bStocks tokenized securities are distinct instruments. Store their instrument type, underlying ticker, venue/product identifier, quote currency, trading calendar, custody/ownership semantics and eligibility separately. Do not represent bStocks as direct share ownership.
- Binance Stocks product/API eligibility varies by jurisdiction and account permissions. Treat unavailable or unverified eligibility as unavailable; never bypass regional restrictions or silently switch the user to another broker.
- Alpaca may be involved by Binance as a clearing/custody partner for its direct stock product, but this project must integrate through Binance's documented interface rather than independently connecting to Alpaca Broker/Trading APIs.
