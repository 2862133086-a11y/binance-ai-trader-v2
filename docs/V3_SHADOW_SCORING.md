# V3 Shadow Scoring

V3 shadow scoring is attached to the independent V3 research collection pipeline.
It consumes the same per-symbol collection record, assembled metrics and
independent data-quality result already present in the research snapshot.

## Scoring gate

A symbol is scored only when all of the following are true:

- The collection result for that symbol is successful.
- The ten-adapter V3 quality gate explicitly passes.
- Metric assembly succeeds and returns a metrics dictionary.
- CoinGecko mapping is verified and scoring-eligible, with a valid rank and
  timestamp accepted by the V3 scorer.

Any failed condition produces a blocked shadow record with no numeric score.
Missing inputs are never replaced with zero.

## Isolation guarantees

- Scores are stored under the snapshot's `shadow_scoring` object, keyed by
  symbol; they are not sorted into a production ranking.
- The snapshot retains `scoring_allowed=false` and `scoring_invoked=false` for
  production scoring. `shadow_scoring_invoked=true` identifies this separate
  research-only calculation.
- `ranking_enabled`, `production_ranking_enabled`, `alerts_enabled` and
  `trading_enabled` remain false.
- Each score carries signed direction context beside magnitude-oriented scores.
- V2.2 files, score fields, ranking consumers and alert paths are untouched.

## Interpretation

V3 total score is out of 120 (100 core + 20 auxiliary). Core admission thresholds
remain 50/65/75; auxiliary points do not change core admission. A shadow
`ranking_eligible` result is research eligibility only and is not permission to
publish a production rank or create a trading signal.

Shadow snapshots are not a validation result. Historical walk-forward and
out-of-sample comparisons against V2.2, including fees, slippage, MAE/MFE and
market-regime analysis, are still required before any production source switch.
