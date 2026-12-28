# Binance console signed-release installer

## Status

This change adds the frontend artifact packager and a root-side installer implementation with unit tests. It is **not yet an end-to-end deployment channel** and it makes no VPS changes. No deploy account, sudoers rule, signing key, SSH key, directory, Caddy route, or GitHub Environment is created by this code.

The current VPS read-only dispatcher remains read-only. Do not add a deployment operation to it.

## Release contract

Build only `frontend/` on Node.js 22 using the committed `frontend/package-lock.json` and `npm ci`. Package only `frontend/dist`.

`deploy/package_console_release.py` creates a bundle containing exactly:

- `manifest.json`: canonical JSON with commit SHA, GitHub workflow run ID, UTC build timestamp, SHA-256 of the compressed frontend archive, file count, and total uncompressed bytes.
- `manifest.sig`: 64-byte Ed25519 signature over the exact manifest bytes.
- `dist.tar.gz`: frontend static files only.

The signing private key is supplied by a future protected GitHub Environment secret. It must never be committed, sent to ChatGPT, or placed on the VPS. The VPS stores only the root-owned Ed25519 public key at `/etc/binance-console/release-signing.pub`.

The package builder rejects symlinks, special files, source maps, key-like files, and `.env*` files. It requires `index.html`, caps file count and uncompressed size, and writes normalized relative archive paths.

## Root installer

`deploy/binance_console_installer.py` is designed to be installed root-owned and invoked with no arguments by one exact sudoers command. It reads only the fixed incoming bundle path and fixed public-key path.

It independently checks:

- fixed directories, owner IDs, group IDs, and modes;
- incoming bundle type, owner, group, mode, link count, and size using `O_NOFOLLOW`;
- exact outer bundle entries and regular-file types;
- Ed25519 manifest signature and canonical manifest schema;
- artifact digest, commit format, workflow run ID, file count, and total bytes;
- normalized archive paths, duplicates, file types, write modes, file count, size, and required `index.html`;
- free disk headroom and a non-overwritable exclusive install lock.

It extracts files manually into a new staging directory, applies `root:caddy` ownership and read-only serving modes, creates a versioned release, and switches only the dedicated `current` symlink atomically. It retains prior releases. If activation verification fails, it restores the exact prior symlink. It never edits the existing PaperHarbor site or Caddy configuration.

Fixed host paths:

- `/var/www/binance-console/releases/<commit>-<run-id>/`
- `/var/www/binance-console/current`
- `/var/lib/binance-console/incoming/bundle.tar`
- `/var/lib/binance-console/state/`

## Receiver implementation

`scripts/binance_console_receiver.py` is the unprivileged forced-command receiver. It accepts only the exact SSH original command `deploy-console`, checks the dedicated account and private incoming directory, bounds stdin to 64 MiB, writes a fixed filename without following links or replacing an existing bundle, and invokes only `/usr/bin/sudo -n /usr/local/sbin/binance-console-install`. It removes only the bundle it created and logs operation/result metadata without logging artifact contents.

The installer expects `/var/lib/binance-console` to be `root:root` 0711 so the deploy account can traverse to its own 0700 incoming directory without listing or writing the parent; `state` remains `root:root` 0700.

## Bootstrap and workflow

`scripts/bootstrap-vps-console-deploy.sh` is the one-time root bootstrap. It refuses to adopt existing target paths, requires checksum-pinned receiver and installer source files, creates only the dedicated `vps-deploy` account and isolated console directories, installs root-owned helpers, installs one forced-command public key, and creates one sudoers drop-in permitting only the no-argument installer wrapper. It does not edit `sshd_config`, existing sudo policy, existing users/keys, Caddy, systemd, or application data. The helper checksums must be pinned and the exact script reviewed before it can be run.

`.github/workflows/vps-console-deploy.yml` listens only for the exact `/deploy-console` comment on issue #189 by the repository owner. It builds the protected `main` frontend using Node 22 and `npm ci`, audits dependencies, signs a bounded release bundle, and transfers it through the forced-command receiver using strict host-key checking. It uses a separate GitHub Environment named `vps-console-deploy`.

Before enabling that workflow, configure the GitHub Environment with required reviewers and add these environment secrets:

- `CONSOLE_RELEASE_SIGNING_PRIVATE_KEY`: Ed25519 PEM private key used only to sign release manifests.
- `VPS_CONSOLE_HOST`: VPS DNS name or IPv4 address.
- `VPS_CONSOLE_USER`: exactly `vps-deploy`.
- `VPS_CONSOLE_SSH_KEY`: private Ed25519 SSH key dedicated to this deploy account.
- `VPS_CONSOLE_KNOWN_HOSTS`: independently verified VPS host-key line(s).

Neither private key is committed, sent to ChatGPT, or installed on the VPS. The VPS receives only the SSH public key and signing public key. Do not add secrets until the Environment protection rules are in place.

## Remaining validation

1. Confirm the pinned helper SHA-256 values continue to match in CI.
2. Complete the full CI/security checks for this PR and review the final diff.
3. Configure the protected GitHub Environment and add the dedicated secrets.
4. After explicit approval, execute the exact bootstrap once and verify the account cannot obtain a shell, PTY, forwarding, arbitrary commands, or broader sudo.
5. Run a signed harmless test artifact end-to-end and verify atomic activation and rollback on the VPS.
6. Add any Caddy route only in a separate change with separate approval.
7. Run end-to-end tests against a disposable host, including malicious bundle tests, replay, lock contention, interrupted activation, and rollback.

## Validation and approval gates

- Run the repository Python tests, Ruff, dependency audit, SBOM, frontend CI, Docker build/security checks, and full-history secret scan.
- Review the exact bootstrap, forced command, receiver, helper, sudoers rule, public key, directory ownership/modes, and rollback behavior before any VPS root write.
- Obtain explicit approval for that exact bootstrap operation.
- Verify a dedicated deploy key and signed harmless test artifact end-to-end before any public route is added.
- Caddy routing is a separate change requiring separate approval and validation of the existing PaperHarbor routes.

The production trading configuration remains paper-only. No backend, database, trading service, API credential, or real-money execution setting is in scope.





## Isolated research-console signed release and deployment

The static page has two distinct release paths:

- `.github/workflows/research-console-release.yml` is a build-only workflow. Its manual mode signs and uploads an artifact using the separate `research-console-release` Environment; it never connects to the VPS.
- `.github/workflows/vps-research-console-deploy.yml` is the protected deployment workflow. It listens only for the repository owner’s exact `/deploy-research-console` comment on issue #189, requires successful `trader.yml` push CI for the exact commit, and uses the `vps-console-deploy` Environment and the fixed `vps-deploy` receiver. The Environment's required reviewers and secret names must be independently verified before use; repository CI cannot attest to these settings.

The deploy workflow signs with the existing console deployment key, which must match the public key already trusted by the VPS installer. It stages exactly `index.html`, `app.js`, and `styles.css` through the dedicated allowlist packager, then transfers the bounded signed bundle using strict SSH host-key checking and the existing fixed `deploy-console` command. The repository contains a one-time root bootstrap script, but there is no evidence from code-only CI that the `vps-deploy` account, receiver, installer, or signing trust anchor are installed on the VPS. This workflow does not add SSH commands, accounts, sudoers rules, or run bootstrap operations. If those host prerequisites are absent or inconsistent, the workflow must fail closed.

The workflow fails closed if the existing `vps-deploy` receiver/installer, host-key pin, protected Environment secrets, or signing trust anchor are missing or inconsistent. It activates the signed release at `/var/www/binance-console/current` only after the protected Environment gate has been satisfied.

**This deployment workflow does not modify Caddy.** A successful release installation alone does not make the page reachable at `/console/`. The separate Caddy route updater remains Draft and requires its own review, one-time root host upgrade, and explicit operation approval. No PaperHarbor root page, existing research JSON route, Paper API, PaperTrader, scheduler, database, or trading mode is changed by the static release workflow.

Before production use, verify the live `vps-deploy` account/receiver/installer and trusted signing public key through a separately approved host verification path. The one-time `vps-deploy` bootstrap and the Caddy route upgrade are distinct privileged host operations; neither is authorized or executed by merging this workflow. Verify that the `vps-console-deploy` Environment has required reviewers and the exact required secret names configured, without exposing any secret values. Do not run the one-time bootstrap or route-upgrade script merely because these workflows have merged. Never send private keys in chat or commit them to the repository.
