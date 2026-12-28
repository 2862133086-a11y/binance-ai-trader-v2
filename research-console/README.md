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
- `.github/workflows/vps-research-console-deploy.yml` is the protected production release operation. It is triggered only by the repository owner commenting the exact `/deploy-research-console` command on issue 189, requires successful `trader.yml` CI for the exact main commit, and uses the `vps-console-deploy` Environment and its signing/SSH secrets. The Environment's required reviewers and secret configuration must be independently verified before use; CI cannot prove those settings from source code.

The deployment workflow stages exactly `index.html`, `app.js`, and `styles.css`, signs them with the existing console deployment key, and sends the bounded bundle through the fixed `deploy-console` receiver. The repository contains a one-time root bootstrap script, but there is no evidence from the code-only CI checks that the `vps-deploy` account, receiver, installer, or signing trust anchor have been installed on the VPS. This workflow does not run that bootstrap or create an SSH account/sudoers rule. If the host prerequisites are absent or inconsistent, deployment fails closed.

A successful release install activates `/var/www/binance-console/current`. **It does not change Caddy.** The page is not publicly reachable at `/console/` until the separate Caddy route updater is installed and explicitly invoked. That host-side updater remains in Draft pending its own review and approval. The one-time `vps-deploy` bootstrap and the Caddy route upgrade are separate privileged host operations; neither is authorized or executed by merging this workflow. No Paper API, PaperTrader, scheduler, database, PaperHarbor root page, or trading mode is changed by these workflows.
