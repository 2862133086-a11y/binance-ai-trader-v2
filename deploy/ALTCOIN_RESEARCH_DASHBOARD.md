# Altcoin research dashboard snapshot deployment

The dashboard consumes a deliberately small public JSON snapshot. It does not read the private JSONL history and does not proxy the FastAPI control API.

## Files and trust boundaries

- Private scan history remains at `/var/lib/binance-altcoin-research/altcoin_scan_history.jsonl` with its existing restrictive permissions.
- The monitor writes only the allowlisted snapshot to `/var/www/paperharbor/research/altcoin-research.json`.
- The snapshot contains public-market observations only. It excludes credentials, account/position/order data, raw warnings, tracebacks, and leverage-context payloads.
- The snapshot is intentionally public and contains `research_only: true` and `trading_enabled: false`.
- Do not expose `/api`, `/api/*`, or FastAPI control endpoints to publish this data.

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

After deploying the reviewed monitor code and unit, reload systemd and restart only the altcoin research service. Verify the public file returns JSON, has a recent `scanned_at`, and contains no fields outside the documented allowlist. Do not start the paper runtime as part of this deployment.
