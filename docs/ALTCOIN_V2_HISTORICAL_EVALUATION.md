# Altcoin anomaly v2 historical outcome evaluation

The offline evaluator is research-only. It reads the private JSONL scan history;
it does not call Binance, access credentials or trading databases, modify the
monitor, publish a public endpoint, or submit orders.

## Run

From the repository root, pass the active JSONL history and any rotated backups
that are still available:

```sh
python -m backend.strategy.altcoin_v2_historical_eval \
  /var/lib/binance-altcoin-research/altcoin_scan_history.jsonl \
  /var/lib/binance-altcoin-research/altcoin_scan_history.jsonl.1 \
  --output /tmp/altcoin-v2-forward-evaluation.json
```

The command is offline and read-only with respect to its inputs. It emits an
aggregate JSON report. Do not copy the private JSONL history to a public web
directory; it contains more fields than the dashboard allowlist.

## Sample construction

- An entry requires a successful per-symbol result, `underlying_type=COIN`,
  successful `anomaly_v2` version 2 score, valid direction, and positive
  `market_context.last_price`.
- Entry time uses the enclosing scan's `scanned_at`; exact ticker quote time
  is not currently recorded, so this is an explicit timing proxy.
- For each 5m, 15m, 60m and 240m horizon, the label is the first later
  observation for the same symbol whose scan time is at or after the target.
- Default maximum lateness is 300 seconds. No interpolation, backward
  matching, missing-value imputation, or synthetic candles are used.
- Forward return is the percentage change from entry last price to the matched
  later last price. Missing matches are excluded and counted.
- Directional accuracy is strict sign agreement for up/down only; neutral
  entries are excluded. It is a descriptive statistic, not a probability.
- Score bands (0-10, 10-20, 20-40, 40-60, 60-100) are descriptive groupings,
  not trading thresholds. Overlapping entries are retained, so samples are
  not statistically independent.

## Interpretation and limitations

This is an initial observational study, not a backtest of an executable
strategy. The scanner selects at most 20 symbols from a changing liquidity
universe, so selection and survivorship effects remain. A ticker's last price
is not a fill price; fees, spread, slippage, funding, and liquidation are not
modeled. The current history retention/rotation policy also bounds the
available sample window. Results must be reported with sample counts and
coverage, separated by horizon and score band. Do not infer predictive power
from small samples or change score weights/profile thresholds from this report
alone.

A later validation stage should use a chronological train/calibration/test split,
a fixed universe definition, confidence intervals, and a separate untouched
out-of-sample period before any threshold or weight change is considered.
