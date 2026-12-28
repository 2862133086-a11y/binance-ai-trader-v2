# Isolated altcoin research deployment channel

## Status

Implementation is present in this branch and under CI validation. It does not install anything on a VPS, create credentials, change a live service, or enable trading until the separate one-time bootstrap and protected deployment workflow are deliberately run.

## Scope

The channel deploys only the read-only altcoin research application to `/opt/binance-altcoin-research` and may restart only `binance-altcoin-research.service` after a verified successful installation. It must not modify the main backend, console, Caddy, databases, credentials, trading configuration, or any other service.

The first reviewed source allowlist for the current monitor dependency graph is deliberately narrow:

- `backend/strategy/altcoin_monitor.py`
- `backend/strategy/altcoin_public_snapshot.py`
- `backend/strategy/altcoin_scanner.py`
- `backend/strategy/altcoin_anomaly.py`
- `backend/security/redaction.py`
- `backend/security/__init__.py`
- `backend/market_data/binance_futures.py`
- `backend/market_data/kline_provider.py`
- `backend/market_data/kline_integrity_checker.py`
- `backend/market_data/market_data_cache.py`
- `backend/market_data/data_validator.py`
- `backend/market_data/http_client.py`
- `backend/market_data/__init__.py`

The service currently uses Python standard-library modules for this dependency path; the deployment must not install packages or run `pip` on the VPS. This list must be revalidated against imports at the exact release commit and must fail closed if a required import is outside the allowlist. Do not bundle the entire `backend/` tree.

The scanner's leverage context is obtained from public futures open-interest and funding-rate endpoints; the deployment must not add authenticated endpoints or credentials. This source review does not itself prove runtime network policy or live host state.

The application continues to publish its existing public snapshot at:

- `/var/www/paperharbor/research/altcoin-research.json`
- history remains under `/var/lib/binance-altcoin-research/altcoin_scan_history.jsonl`

The service remains paper-only/read-only. No authenticated exchange endpoints, order endpoints, API keys, or live-trading controls are in scope.

## Existing installer boundary

The repository's existing `deploy/install_altcoin_research_service.sh` is not the new release receiver or application updater. It requires the application code to be present already, validates the existing Caddy route and systemd unit, and with explicit `--activate` replaces the unit file and restarts the service. The new channel must not call this script as a substitute for a signed application deployment, must not package or replace the unit file, and must not make Caddy or systemd configuration changes. The live unit remains an independently managed host prerequisite.

## Identity and command boundary

Use a new dedicated unprivileged account, separate from `vps-deploy` and all existing accounts. Its SSH key must be restricted to a forced command, with PTY, agent forwarding, port forwarding, X11 forwarding, and user rc disabled. The receiver accepts only the exact original command `deploy-altcoin-research`.

The receiver may write one bounded incoming bundle to a fixed private directory and invoke one fixed no-argument root installer through a sudoers rule. It must never accept a path, shell fragment, service name, or arbitrary argument from the client.

The installer and receiver must be separate from the console and main-backend deployment paths. Do not add deployment capability to the read-only VPS dispatcher.

## Signed release contract

The release contains exactly:

- `manifest.json`: canonical JSON containing commit SHA, workflow run ID, UTC build timestamp, artifact SHA-256, file count, total uncompressed bytes, and an explicit release schema/version.
- `manifest.sig`: Ed25519 signature over the exact manifest bytes.
- `research.tar.gz`: bounded archive containing only the approved research application source files.

The GitHub Actions workflow obtains the signing private key only from a dedicated protected GitHub Environment. The private key is never committed, sent in chat, or copied to the VPS. The VPS stores only the root-owned public key.

The package builder and root installer independently enforce file count, compressed and uncompressed byte limits, normalized relative paths, exact entry allowlists, regular-file-only archives, no symlinks/hardlinks/devices/FIFOs, no duplicate paths, and no secret-like files. The installer uses no-follow file opens and rejects unexpected owner, group, mode, link count, or path types.

## Target and activation

The only application target is `/opt/binance-altcoin-research`. Before implementation, verify the live unit's actual `User`, `Group`, `WorkingDirectory`, `ExecStart`, and writable paths. Preserve its existing service account and state/public-output directories.

Activation stages the approved backend tree and uses Linux `renameat2(RENAME_EXCHANGE)` to atomically exchange `/opt/binance-altcoin-research/backend` without replacing the systemd working directory. The service is stopped only after signature, archive, manifest, source and compilation checks pass; only the exact research service is restarted. If activation or live snapshot validation fails, the directory exchange is reversed and only that service is restarted. The host must support `renameat2`; otherwise deployment fails closed.

The installer must validate the candidate code and its required import/runtime checks before activation. After activation, restart only `binance-altcoin-research.service`, then verify it is active and that the public JSON is fresh, valid, and conforms to the expected schema. On failure, restore the previous application files and restart only that same service to recover the prior version.

## Required tests

- exact command and account enforcement;
- PTY/forwarding/shell rejection at bootstrap/configuration review;
- bounded transfer and rejection of empty, oversized, truncated, or pre-existing bundles;
- signature failure, manifest canonicalization/schema errors, digest mismatch, and replay;
- path traversal, absolute paths, duplicate entries, symlinks, hardlinks, devices, FIFOs, and special files;
- unexpected files, secret-like names, file-count and size limits;
- unsafe incoming path owner/mode/link-count and symlink rejection;
- concurrent-install lock behavior;
- interrupted staging/activation and rollback;
- only the exact research service can be restarted;
- post-deploy service and public snapshot validation;
- proof that the console, Caddy, main backend, database, trading configuration, and other services remain untouched.

## Workflow and bootstrap gates

The workflow `.github/workflows/vps-altcoin-research-deploy.yml` is manual-only (`workflow_dispatch`), restricted to this repository's `main`, requires a successful `trader.yml` push CI run for the exact commit, runs deployment-boundary regression tests, and uses protected Environment `vps-altcoin-deploy`, strict SSH host-key checking, a dedicated SSH key, and the exact forced command `deploy-altcoin-research`. Configure these Environment secrets after reviewing the bootstrap: `ALTCOIN_SIGNING_PRIVATE_KEY_B64`, `ALTCOIN_DEPLOY_SSH_PRIVATE_KEY`, `ALTCOIN_DEPLOY_KNOWN_HOSTS`, `ALTCOIN_DEPLOY_HOST`, and `ALTCOIN_DEPLOY_USER` (must equal `altcoin-deploy`).

A one-time VPS bootstrap is a separate privileged operation. `scripts/bootstrap-vps-altcoin-research-deploy.sh` accepts only the Ed25519 release public key and dedicated SSH public key, verifies the receiver and installer Git blob IDs, requires the existing target/backend directories and service account to have safe ownership/access, and refuses pre-existing dedicated identities or paths. It creates one dedicated locked account, one forced-command authorized key, one root-owned public signing key, one 0700 incoming/state area, and one exact no-argument sudoers drop-in. It does not edit `sshd_config`, global sudoers, systemd units or Caddy. Before it is run, the exact script, source pins, account/key restrictions, directory ownership and modes, sudoers entry, public signing key, and rollback procedure must be reviewed. The bootstrap must refuse to overwrite any pre-existing target and must not edit `sshd_config`, global sudoers, existing users/keys, Caddy, unrelated systemd units, or application state.

No bootstrap or VPS write has been performed by this PR. The already granted approval covers only this dedicated channel's stated scope; any newly discovered host changes outside that scope requires separate approval. A successful CI run and merged PR are prerequisites, not proof of VPS installation.

## End-to-end acceptance

The feature is complete only when the live dashboard is displaying the live public research snapshot generated by the newly deployed code, with at most 20 results ordered by `anomaly_score` descending, missing scores last, and symbol ascending as the stable tie-breaker. The verification must inspect actual live data and browser-visible behavior, not merely a successful GitHub Actions run.


## One-time installer migration for the v2 release

The original VPS bootstrap installed the 13-file installer (Git blob
`f8f3508165d85adf2211c0b69d0fcf52e44c25db`). The v2 release expands the
signed backend allowlist to 15 files and updates the installer
(Git blob `d319c87ee54d14c27e350008fa95e7f546191f9b`). The existing forced
receiver invokes the installed root installer, so it cannot deliver a release
whose manifest has 15 files until that root installer is upgraded once.

Use `scripts/upgrade-vps-altcoin-research-installer.sh` for this narrowly
scoped migration. It requires root and the exact new installer source file.
It verifies the source Git blob, the installed old installer Git blob, the
unchanged receiver Git blob, the dedicated sudoers rule, deployment directory
ownership/modes, release public key, service account, and active research
service. It refuses any unknown or modified installer/receiver state.

Example, after obtaining the exact `main` version of
`deploy/binance_altcoin_research_installer.py` on the VPS:

```bash
sudo bash scripts/upgrade-vps-altcoin-research-installer.sh deploy/binance_altcoin_research_installer.py
```

The migration atomically replaces only
`/usr/local/sbin/binance-altcoin-research-install`. It does not restart the
research service and does not change the receiver, sudoers, SSH configuration,
systemd, Caddy, application files, databases, trading configuration, or
credentials. If the installed installer is already at the exact new blob, it
is idempotent; if it is not the exact known old blob, it fails closed.

This one-time root command is a manual host operation because the existing
forced-command channel deliberately does not expose arbitrary root execution
or self-update capability. After it succeeds, re-run the protected manual
`vps-altcoin-research-deploy.yml` workflow and verify the live service and
snapshot as described above.
