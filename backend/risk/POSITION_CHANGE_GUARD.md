# Position-change risk guard

The pure policy evaluator in `position_change_guard.py` encodes the project's
no-martingale rules. The current PaperTrader integration is a local paper
account safeguard, not yet the final unified multi-asset portfolio gate.

## Enforced decisions

- Trend-add calculations call the guard and are rejected when net unrealized
  PnL evidence is missing, zero, or negative, or aggregate stop risk increases.
- Persistent PaperTrader accounts save the last approved trade-risk amount in
  the same account-risk snapshot as balance and position state.
- Partial-fill OPEN orders are checked against the risk of the full submitted
  quantity, not just the first small fill. Later fills cannot push aggregate
  stop risk beyond that persisted order cap; the completed trade's actual
  stop risk replaces the temporary cap when the position is fully closed.
- After one or two consecutive losing trades, a new trade cannot exceed the
  previous approved trade-risk amount. Missing prior-risk evidence (including
  legacy loss snapshots) fails closed.
- Three consecutive losses continue to trigger the account-level daily halt.
- An active risk-reduction cooldown blocks new entries when explicitly passed
  to the pure evaluator.
- A reduce-position action cannot increase notional or stop risk.

## Integration boundary

- PaperTrader uses the guard for ordinary new-position risk escalation and
  non-persistent trend-add evaluation.
- Persistent ADD execution remains disabled because a dedicated ADD order
  intent, atomic fill settlement and unified-ledger event chain are not yet
  implemented.
- The guard does not itself persist cooldown timestamps or submit orders.
  The future unified multi-asset runtime must source loss streaks and risk
  snapshots from the authoritative shared ledger and apply the gate atomically
  before every risk-increasing action.
- Paper trading only; no broker or live-order interface.
