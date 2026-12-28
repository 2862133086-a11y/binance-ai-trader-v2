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

This directory has an isolated signed-artifact workflow at
`.github/workflows/research-console-release.yml`. It packages this directory
as the artifact root (not `frontend/dist`) and runs the same strict archive,
manifest, and Ed25519 signing checks used by the static installer.

The workflow's manual release mode uploads a signed artifact only. It does
not connect to a server or activate a release. Configure the protected
`research-console-release` GitHub Environment and its
`CONSOLE_RELEASE_SIGNING_PRIVATE_KEY` secret before using that mode. Do not
reuse the legacy `vps-console-deploy.yml` workflow or its `vps-deploy` identity
until the live VPS account, receiver, installer, signing-key pin, and Caddy
route have been independently reconciled and separately approved. No host
configuration or trading service is changed by this workflow.
