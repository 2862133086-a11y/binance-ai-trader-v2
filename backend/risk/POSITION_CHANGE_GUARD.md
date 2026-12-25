# Position-change risk guard

The pure policy evaluator in `position_change_guard.py` encodes the project's
no-martingale rules for future execution-layer integration.

## Enforced decisions

- An add-position request is blocked when net unrealized PnL evidence is
  missing, zero, or negative.
- An add-position request is blocked when aggregate stop risk increases.
- After a losing trade, a new trade cannot exceed the previous approved
  trade-risk amount; missing risk evidence blocks the request.
- Three or more consecutive losses produce a cooldown breach.
- An active risk-reduction cooldown blocks new entries even if the proposed
  risk is smaller.
- A reduce-position action cannot increase notional or stop risk.

## Integration boundary

This module is a pure evaluator. It does not persist loss streaks, establish
cooldown timestamps, submit orders, or enforce policy by itself. The trading
runtime must source loss streaks and risk snapshots from the authoritative
unified account ledger and call this guard atomically before every position
increase/new order. Until that integration and its persistence/restart tests
are complete, this module is not represented as a production hard gate.
Paper trading only; no broker or live-order interface.
