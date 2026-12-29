# V3 Independent Research Runtime

The V3 runtime is a separate read-only process. It does not replace or share the
V2.2 scanner process, snapshot, service account, state directory, or public
PaperHarbor output.

## Runtime cycle

1. Discover at most 20 liquid Binance USD-M USDT perpetual altcoin candidates.
2. Validate the CoinGecko USD top-250 snapshot and apply the global market-cap
   Top-10 exclusion before any candidate-specific collection.
3. Start one Binance diff-depth WebSocket for the filtered candidate set.
4. Wait up to 25 seconds for synchronized local books, then collect the ten
   V3 adapter inputs. An unavailable book fails the existing hard quality gate.
5. Stop the depth WebSocket and atomically write one private JSON snapshot.
6. Wait for the next five-minute cycle.

The output is written to `/var/lib/binance-v3-research/latest.json` with mode
0600. The CoinGecko cache is stored in the same private state directory. No
public dashboard file is written.

## Safety properties

- The runtime invokes `run_v3_research_collection_cycle`, which enforces the
  CoinGecko Top-10 gate before calling the collector.
- It never invokes the V3 scorer. `scoring_allowed`, `scoring_invoked`,
  `ranking_enabled`, and `trading_enabled` are always false in the runtime
  envelope.
- No Binance account credentials, order endpoints, or order execution code are
  used.
- The systemd unit uses a dedicated `binance-v3-research` account and
  `/var/lib/binance-v3-research` state directory. It does not write to the
  V2.2 or PaperHarbor paths.
- Missing CoinGecko configuration or invalid/stale data fails closed before
  candidate collection.

## VPS configuration

The isolated service expects `/etc/binance-v3-research.env` to be provisioned
outside the repository with the CoinGecko Demo API key. The file must be owned
by root and the V3 service group, mode 0640. Do not commit or send the key in
chat. The unit's `EnvironmentFile` is optional at process startup so the
service can start in a visibly fail-closed state while configuration is absent.

The dedicated service requires a separate signed release and a narrowly
scoped installer/receiver allowlist. The existing V2.2 altcoin deployer must
not be repurposed because its installer swaps the V2.2 backend tree and
validates the V2.2 public snapshot.
