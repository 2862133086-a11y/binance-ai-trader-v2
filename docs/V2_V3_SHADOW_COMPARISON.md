# V2.2 / V3 Shadow Comparison

## Purpose and safety boundary

This is an offline research comparison. It does not replace the V2.2 score,
change the dashboard's production-facing V2.2 fields, create alerts, or enable
trading. The V3 service continues to publish its own private `latest.json`
snapshot and a separate append-only history.

## History sources

- V2.2: the private JSONL scan history written by `backend.strategy.altcoin_monitor`
  (default `data/altcoin_scan_history.jsonl`). Rotated files should be supplied
  together when running an evaluation.
- V3: `/var/lib/binance-v3-research/history.jsonl`, appended by the independent
  V3 research runtime. The file is private (mode 0600), bounded to 50 MiB, and
  rotates through three backups. `latest.json` remains a separate atomic snapshot.

## Exact time alignment

A pair is created only when both observations have the same normalized symbol
and exactly the same close timestamp for the latest closed 5-minute candle:

- V2.2 uses `anomaly_v2.source_timestamps_ms.price_volume`.
- V3 records `collection.results[SYMBOL].window_close_times_ms.target_5m`.

Timestamp tolerance is zero. The comparator does not use nearest-neighbor
matching, interpolation, forward filling, or future observations. This is
stricter than matching the two scheduler timestamps and ensures the compared
observations refer to a common closed 5m boundary. V3's primary score still
uses its agreed 15m core inputs; the shared 5m close is only the join key.

## Universe differences

V3 requires verified CoinGecko mapping and excludes global market-cap ranks
1–10 before collection. V2.2 does not currently apply that same gate. Therefore
the report preserves V2-only and V3-only observation counts and never treats
unmatched candidates as zero scores. A missing V3 observation is not evidence
that V2.2 missed a valid opportunity, and vice versa.

## Run the offline comparison

After both independent history files contain observations:

```bash
python -m backend.strategy.altcoin_v3_shadow_comparison \\
  --v2-history data/altcoin_scan_history.jsonl data/altcoin_scan_history.jsonl.1 \\
  --v3-history /var/lib/binance-v3-research/history.jsonl \\
  --output data/v2-v3-shadow-comparison.json
```

Include every retained V2.2 and V3 history segment in chronological coverage.
The report contains only exact matched pairs, source counts, eligibility and
blocked states. V2.2 final score (0–100), V3 core score (0–100), V3 auxiliary
score (0–20), and V3 total score (0–120) remain separate fields; do not subtract
or compare unlike scales as if they were the same model.

The report is research-only and explicitly sets production ranking, alerts,
and trading to false. It is not a backtest or an out-of-sample performance
claim. Historical outcome evaluation, Top-k precision/recall, costs, MAE/MFE,
walk-forward splits and calibration remain separate later work.
