# Order-book history for altcoin anomaly research

This module stores Binance public USD-M perpetual order-book snapshots in a
local SQLite database. It computes top-20 bid/ask notional depth, mid-price,
spread in basis points, and book imbalance.

The scorer's order-book inputs are derived only after a baseline exists:
- depth change = (current total top-20 notional depth / baseline depth - 1) * 100
- spread change = (current spread / baseline spread - 1) * 100

The default baseline separation is five minutes; the accepted baseline window
is one hour and retention is seven days. Stale snapshots, invalid books,
duplicate timestamps and out-of-order timestamps are rejected. The database
file is restricted to mode 0600. First observations return baseline_pending
and do not invent a zero change.

Liquidity quality is deliberately returned as unrated. A reliable good/fair/poor
classification requires calibration against each contract's spread, executable
depth, volatility and quote volume; a single universal threshold would mislabel
thin and high-priced markets.

This is a storage and calculation primitive only. A scheduled collector and
scanner/dashboard integration are still required before the 10-point order-book
factor can be populated for every candidate. The module is research-only and
does not access account APIs or execute orders.
