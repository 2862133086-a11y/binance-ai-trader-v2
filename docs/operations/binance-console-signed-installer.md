# Binance console signed-release installer

## Status

This change adds the frontend artifact packager and a root-side installer implementation with unit tests. It is **not yet an end-to-end deployment channel** and it makes no VPS changes. No deploy account, sudoers rule, signing key, SSH key, directory, Caddy route, or GitHub Environment is created by this code.

The current VPS read-only dispatcher remains read-only. Do not add a deployment operation to it.

## Release contract

Build only `frontend/` on Node.js 22 using the committed `frontend/package-lock.json` and `npm ci`. Package only `frontend/dist`.

`deploy/package_console_release.py` creates a bundle containing exactly:

- `manifest.json`: canonical JSON with commit SHA, GitHub workflow run ID, SHA-256 of the compressed frontend archive, file count, and total uncompressed bytes.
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

## Not yet implemented

The following are deliberately separate remaining steps:

1. A one-time bootstrap script that creates `vps-deploy`, directories, receiver, installer, public key, and exact permissions without touching existing accounts, SSH daemon settings, sudo policy for other users, Caddy, systemd, or application data.
4. A protected GitHub Environment, signing-key setup, separate deploy SSH key, pinned host key, actor/issue-gated workflow, and deployment audit/reporting.
5. End-to-end tests against a disposable host, including malicious bundle tests, replay, lock contention, interrupted activation, and rollback.

Do not create a deployment workflow that assumes these host-side controls exist. Do not upload any private key to the VPS. The deploy account must not be in `sudo` or `caddy`, and must not write to release or state directories.

## Validation and approval gates

- Run the repository Python tests, Ruff, dependency audit, SBOM, frontend CI, Docker build/security checks, and full-history secret scan.
- Review the exact bootstrap, forced command, receiver, helper, sudoers rule, public key, directory ownership/modes, and rollback behavior before any VPS root write.
- Obtain explicit approval for that exact bootstrap operation.
- Verify a dedicated deploy key and signed harmless test artifact end-to-end before any public route is added.
- Caddy routing is a separate change requiring separate approval and validation of the existing PaperHarbor routes.

The production trading configuration remains paper-only. No backend, database, trading service, API credential, or real-money execution setting is in scope.
