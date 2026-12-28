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

This directory is not yet wired to a production release workflow. Do not
deploy it through the existing `vps-console-deploy.yml` workflow until its
legacy issue trigger, `vps-deploy` account, signing-key pin, host bootstrap,
and Caddy route have been reconciled with the current VPS state. No host
configuration or trading service is changed by this source directory.
