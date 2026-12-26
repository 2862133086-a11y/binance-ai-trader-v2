# Altcoin research dashboard snapshot deployment

The dashboard consumes a deliberately small public JSON snapshot. It does not read the private JSONL history and does not proxy the FastAPI control API.

## Files and trust boundaries

- Private scan history remains at `/var/lib/binance-altcoin-research/altcoin_scan_history.jsonl` with its existing restrictive permissions.
- The monitor writes only the allowlisted snapshot to `/var/www/paperharbor/research/altcoin-research.json`.
- The snapshot contains public-market observations only. It excludes credentials, account/position/order data, raw warnings, tracebacks, and leverage-context payloads.
- The snapshot is intentionally public and contains `research_only: true` and `trading_enabled: false`.
- Do not expose `/api`, `/api/*`, or FastAPI control endpoints to publish this data.

## Synchronize the isolated research copy

The production monitor runs from `/opt/binance-altcoin-research` with
`/usr/bin/python3`. Do not use the main application virtual environment and
do not run the older `sync_approved_altcoin_release.py`, which targets the
main trading application.

The dedicated `sync_altcoin_research_dashboard_release.py` is pinned to
reviewed source commit `1d083cd4a2a7e83c3d157d5c9c40597c191c6de5`. It fetches
the PR #180 ref without checking out or resetting the source work tree, checks
that the pinned commit is an ancestor of the PR ref, and verifies the existing
scanner, anomaly, and redaction modules match that release. It touches only
`altcoin_monitor.py` and the new `altcoin_public_snapshot.py`. The old monitor
is backed up under a root-only directory before atomic replacement. No other
files are deleted or changed.

Run the default read-only destination preflight first:

```sh
sudo /usr/bin/python3 /home/ubuntu/binance-ai-trader-v2/deploy/sync_altcoin_research_dashboard_release.py
```

Only after reviewing a successful preflight, apply the two-file sync:

```sh
sudo /usr/bin/python3 /home/ubuntu/binance-ai-trader-v2/deploy/sync_altcoin_research_dashboard_release.py --apply
```

This sync does not change systemd, Caddy, website files, permissions, private
JSONL history, or any trading/runtime setting. Verify Python imports and the
monitor's `--help` before separately changing the service unit. The installer script points to the isolated directory and system Python. Its default mode is a read-only preflight; only an explicit `--activate` replaces the existing unit and restarts the research service. It deliberately does not enable the service or change its boot-time enablement state. Activation backs up the prior unit and restores it if unit installation, verification, `daemon-reload`, or service restart fails. If the service was active before activation, rollback attempts to restart the restored unit; if it was inactive, rollback leaves it stopped. Do not run `--activate` until the public directory ACL, Caddy route, and systemd unit have each been reviewed and prepared.

## Directory permissions

Create only the dedicated export directory. Do not change permissions on the private research state directory or the website root:

```sh
sudo setfacl -m u:binance-altcoin-research:--x /var/www/paperharbor
sudo install -d -o root -g caddy -m 0750 /var/www/paperharbor/research
sudo setfacl -m u:binance-altcoin-research:rwx,u:caddy:rx /var/www/paperharbor/research
```

The research systemd unit must include the public output argument and writable path:

```ini
--public-output /var/www/paperharbor/research/altcoin-research.json
ReadWritePaths=/var/lib/binance-altcoin-research /var/www/paperharbor/research
```

The writer atomically replaces the snapshot and sets the file mode to 0644. The parent website directory receives only an execute ACL for the research identity, allowing traversal but not directory listing. The snapshot is public by design; never place private fields in its allowlist.

## Caddy route

Inside the existing `paperharbor.duckdns.org` site block, place this exact route after the existing blocked-path handler and before the catch-all SPA handler:

```caddy
@altcoinResearch path /research/altcoin-research.json
handle @altcoinResearch {
    header Cache-Control "no-store"
    file_server
}
```

Keep the existing `/api`, `/api/*`, and `/healthz` blocking rule unchanged. The site root already maps this route to `/var/www/paperharbor/research/altcoin-research.json`.

Validate before reloading Caddy:

```sh
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

The installer performs `daemon-reload` and restarts only the altcoin research service when invoked with `--activate`; do not repeat those actions manually unless recovering from a documented failure. Verify the public file returns JSON, has a recent `scanned_at`, and contains no fields outside the documented allowlist. The installer does not run `systemctl enable`; preserve the service's existing boot-time enablement state. Do not start the paper runtime as part of this deployment.
