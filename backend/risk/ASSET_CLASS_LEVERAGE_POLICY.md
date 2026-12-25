# Asset-class leverage and risk policy

## Status and scope

This is a risk-policy requirement for the paper-trading system, not permission to use real leverage or a claim that an equity margin model is already implemented. No specific leverage multiple is approved by this document. The system remains paper-only.

## Relative risk preference

- US equities may have a moderately more permissive leverage/risk appetite than crypto, but only within explicit, separately configured asset-class limits.
- Crypto remains conservative. Altcoin notional exposure is capped at 65% of unified account equity (a 60–70% design band, with 65% as the current hard ceiling), not a target allocation; stop-risk sizing may force a materially smaller position. Altcoins receive strict loss-risk limits; crypto leverage remains disabled. directional crypto shorts remain disabled until the complete derivatives margin, maintenance-margin, liquidation and gap-loss model is accepted.
- US equities and altcoins are mutually exclusive: the portfolio risk gate rejects any state that contains both an open US-equity position and an open altcoin position. The equity preference must not increase the unified account's maximum tolerable loss or override account-level risk controls.

## Non-negotiable sizing rule

Position quantity is derived from the allowed loss budget and stop distance, including fees, spread, slippage and adverse gap assumptions. Leverage changes capital/margin usage; it does not increase the permitted loss on a trade. A wider stop therefore reduces size. A tighter stop is not assumed executable at its trigger price.

## Equity-specific leverage gates

Before any leveraged equity paper order can be enabled, the simulator must validate:

- buying power and initial/maintenance margin under the configured account model;
- overnight, weekend and event-driven gap stress, including conservative adverse fills;
- regular-session versus pre/post-market liquidity and spread differences;
- halts, LULD pauses, stale/crossed quotes and market-session boundaries;
- margin calls, forced liquidation ordering/costs and residual negative-equity handling;
- short-sale locate/borrow availability, borrow fees, recalls and applicable short-sale restrictions before any short position;
- total portfolio exposure, concentration, correlated positions, FX exposure and the shared account loss budget.

Unknown, stale, inconsistent or unsupported inputs must fail closed: reject new leveraged exposure, while preserving monitoring and safe exit/reconciliation behavior.

## Dynamic throttling

The risk engine should reduce equity leverage as volatility, spreads, market impact, event risk, gap risk, correlation or portfolio drawdown rises. It may allow a more permissive setting only when data is fresh, liquidity is sufficient, margin coverage is verified and all account-level limits pass. Earnings, major announcements, halts, abnormal volatility, thin pre/post-market trading or stale data should tighten limits or block new positions.

## Calibration and release gates

- Do not hardcode an aggressive multiplier based only on user preference.
- Calibrate asset-class caps and risk budgets with walk-forward and out-of-sample tests, stress scenarios, transaction-cost sensitivity and a sustained paper-trading period.
- Report both notional leverage and stop-defined worst-case loss; do not use leverage alone as a risk metric.
- Keep equity paper execution disabled until the unified portfolio ledger and equity-specific execution/margin model pass acceptance.
- Never connect Alpaca Broker/Trading API or any real brokerage order endpoint as part of this work.


## Initial code foundation

`backend/risk/unified_portfolio_risk.py` adds a pure cross-asset risk gate. It aggregates crypto and US-equity gross exposure and stop-plus-gap stress loss in a common reporting-currency basis, checks per-asset-class and total limits, requires fresh FX marks, checks shared available buying power, keeps crypto leverage disabled, and allows an equity leverage candidate up to 3x only when margin-model, gap-stress, liquidity and margin-coverage flags are all explicitly true; requests above 3x are blocked with a human-notification flag. It also enforces mutual exclusion between US equities and altcoins. It does not source FX marks, calculate broker-specific margin, or submit orders. It is not yet wired into the live paper runtime; equity order execution remains disabled.
