# Privacy-preserving altcoin v2 historical evaluation publication

## Decision

Do not extend the `vps-admin-ro` SSH dispatcher to read the private scan-history directory.

The live research service writes its JSONL history to
`/var/lib/binance-altcoin-research/altcoin_scan_history.jsonl`. The systemd
unit runs as `binance-altcoin-research` with `StateDirectoryMode=0700` and
`UMask=0077`. The existing `vps-admin-ro` account is deliberately
unprivileged and has no application-data access. Adding ACLs, group membership,
sudo, or a privileged file-reading helper solely for model evaluation would
expand the VPS access boundary and is not justified.

## Recommended architecture

Generate the historical evaluation report locally under the existing
`binance-altcoin-research` service identity, which already owns the private
history. Publish only a strictly allowlisted aggregate report alongside the
existing public research snapshot. Do not export or expose the JSONL history.

The existing offline evaluator
`backend.strategy.altcoin_v2_historical_eval` is the calculation source of
truth. A future implementation should invoke its pure evaluation functions
from the monitor process (or a narrowly scoped same-user scheduled task), not
duplicate the scoring or matching rules.

### Data flow

1. The monitor appends each scan to its private JSONL history as it does today.
2. A bounded local evaluation reads only the active history and the configured
   rotated backups, using the existing COIN-only and successful-v2 filters.
3. It computes the existing 5m, 15m, 60m, and 240m descriptive forward-return
   summaries and score bands.
4. A separate public snapshot writer serializes only a fixed schema containing
   aggregate counts, horizon summaries, score-band summaries, coverage,
   unmatched counts, report timestamp, and method/limitation metadata.
5. The public report is atomically replaced in the already configured public
   research directory. It contains no per-symbol history, timestamps for
   individual observations, raw records, credentials, account information,
   or trading instructions.

The current public snapshot endpoint and Caddy route should be reused only if
the new aggregate object can be safely added to its existing allowlisted JSON
schema. Otherwise, the implementation must use a separately reviewed exact
route; it must not broaden a generic directory handler.

## Required implementation safeguards

- Keep the private history directory at its current ownership and mode. Do not
  grant `vps-admin-ro`, Caddy, or any other account read access to it.
- Do not add a new SSH operation, sudo rule, setuid helper, ACL, or Linux group.
- Keep report generation offline: no Binance requests, API keys, account
  endpoints, order APIs, database reads, or shell execution.
- Bound work per run: cap input bytes, records, and evaluation duration; fail
  closed with a small status-only report when limits are exceeded. Do not
  truncate silently and then present partial results as complete.
- Read active and rotated files using regular-file/no-symlink checks. Handle
  rotation races as an incomplete report rather than following unexpected
  paths.
- Preserve the evaluator's existing timestamp proxy, 300-second maximum
  lateness, no interpolation/backfill, neutral-direction exclusion, and
  overlapping-sample caveat.
- Public output must be written atomically with restrictive temporary-file
  permissions and the existing public directory's intended owner/group/mode.
- Validate the public schema with positive and negative tests, including
  attempts to inject arbitrary record fields, symbols, timestamps, and
  non-finite numbers.
- Keep `research_only=true` and `trading_enabled=false`; this report must
  never become an alert, execution signal, or strategy input.
- Do not change the current seven scoring weights, liquidity thresholds,
  legacy alerts, Paper/Live configuration, or order execution.

## Performance and retention

The monitor rotates the private history at a configured byte limit. The
implementation must inspect the actual active/backup sizes and avoid parsing
unbounded history every five-minute cycle. Prefer a bounded cadence or a
separate same-user timer if repeated full scans would exceed the service's
CPU/memory budget. Any cadence must be explicit in the report metadata.

A missing horizon match is expected while new history accumulates. Report
sample counts and coverage per horizon; never fabricate future observations.
The report must clearly state that the scanner's changing top-liquidity
universe creates selection/survivorship effects and that prices are observed
last prices, not fills. Fees, spread, slippage, and funding are not modeled.

## Acceptance gates before implementation

1. Add unit tests for bounded input handling, rotation races, schema allowlisting,
   atomic output, and the existing evaluator's matching semantics.
2. Add integration tests proving that only aggregate report fields reach the
   public snapshot and no raw JSONL content is serialized.
3. Extend the signed research release allowlist only for the reviewed evaluator
   and report-writer code; keep exact path and size limits.
4. Verify the current public snapshot contract and browser consumers remain
   backward compatible.
5. Run CI, dependency/security checks, and a local fixture-based evaluation.
6. Deploy only through the existing signed research release workflow after
   separate deployment approval. Confirm the service remains paper-only and
   no order/account APIs are called.

## Current status

Design only. This document does not change the monitor, systemd units, VPS
permissions, SSH dispatcher, Caddy configuration, public endpoint, or deployed
service. A separate implementation PR and deployment review are required.
