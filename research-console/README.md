# Isolated altcoin research console

This is a standalone static page. It reads only the public snapshot at
`/research/altcoin-research.json`. It does not import the trading dashboard,
call the Paper API, access account data, or expose mutation controls.

## Trust checks

The browser rejects the complete snapshot unless schema version 2 and the
`research_only=true` / `trading_enabled=false` flags are present. Every row
must have a USDT symbol, `underlying_type=COIN`, and an object market context.
The response is bounded to 256 KiB and 20 rows. Data older than five minutes
is visibly marked stale; it is not represented as current.

All API-provided strings are rendered with DOM `textContent`, never HTML
injection. The page uses a same-origin, fixed public snapshot URL and sends no
cookies or credentials.

## Local validation

Run:

```sh
node --test research-console/app.test.js
```

## Deployment boundary

Two workflows are intentionally separate:

- `.github/workflows/research-console-release.yml` creates a signed artifact for inspection only. Its `research-console-release` Environment key is not assumed to match the VPS trust anchor.
- `.github/workflows/vps-research-console-deploy.yml` is the protected production release operation. It is triggered only by the repository owner commenting the exact `/deploy-research-console` command on issue 189, requires successful `trader.yml` CI for the exact main commit, and uses the existing protected `vps-console-deploy` Environment and its signing/SSH secrets.

The deployment workflow stages exactly `index.html`, `app.js`, and `styles.css`, signs them with the existing console deployment key, and sends the bounded bundle through the existing fixed `deploy-console` receiver. It does not add an SSH command, account, sudoers rule, or root bootstrap. If the existing `vps-deploy` receiver/installer and signing trust anchor are not already installed and consistent, the preflight or signature verification fails closed.

A successful release install activates `/var/www/binance-console/current`. **It does not change Caddy.** The page is not publicly reachable at `/console/` until the separate Caddy route updater is installed and explicitly invoked. That host-side updater remains in Draft pending its own review and approval. No Paper API, PaperTrader, scheduler, database, PaperHarbor root page, or trading mode is changed by these workflows.
