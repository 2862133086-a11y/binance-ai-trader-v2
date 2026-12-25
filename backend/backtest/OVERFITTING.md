# Backtest overfitting diagnostic

`backend.backtest.overfitting.evaluate_probability_of_backtest_overfitting`
implements a combinatorially symmetric cross-validation (CSCV) estimate of the
probability of backtest overfitting (PBO).

## Input contract

Supply 2–100 candidate strategies. Each candidate must provide a unique
`strategy_id` and a list of returns for the same 4–16 even number of
equal-duration, non-overlapping time slices. Returns must be finite numbers.
The caller is responsible for constructing the slices without look-ahead and
for deciding whether returns are net of fees, funding, borrow costs, slippage,
and market impact.

The evaluator enumerates half-slice in-sample/out-of-sample partitions. It
requires the first slice to be in-sample so each complementary pair is counted
once. For each split it selects the in-sample winner, ranks that winner among
all candidates on the out-of-sample half, and estimates PBO as the fraction of
splits where the selected winner ranks below the out-of-sample median. Exact
ties at the median contribute one half.

## Interpretation and limits

- A higher PBO indicates that in-sample winners frequently fall below the
  out-of-sample median within the supplied candidate universe.
- The result is conditional on the supplied strategies, slice boundaries,
  return definition, and candidate universe.
- It does not correct survivorship bias, data mining, changing market regimes,
  non-independent slices, or omitted execution costs.
- It is a diagnostic, not a profitability forecast or strategy ranking.
- The function never chooses a strategy, changes risk limits, promotes a
  candidate, or authorizes deployment. Promotion remains a separate manually
  governed process.


## Frozen candidate-universe evidence

Use `backend.backtest.candidate_universe.freeze_candidate_universe` to create a
deterministic snapshot before comparing or tuning candidates. The snapshot
binds the sorted candidate IDs and explicit exclusions to a dataset SHA-256,
UTC timestamp, source description, and inclusion rule. Persist the returned
snapshot with the experiment record. Before reusing it, call
`validate_candidate_universe` with the exact candidate IDs and dataset hash;
any drift or tampering is rejected.

This is a process control, not a statistical correction. The caller must build
the source universe point-in-time and include instruments that later delisted,
were suspended, removed, or became inactive. The snapshot explicitly reports
`survivorship_bias_corrected=false`; it cannot prove that the upstream source
was complete and is not integrated automatically into every research entry
point yet.
