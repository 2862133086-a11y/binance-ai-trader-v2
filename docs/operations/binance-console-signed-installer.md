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

## Dedicated /console/ Caddy route updater

This is a separate, fixed operation. It does not accept Caddyfile text, paths, shell fragments, service names, or command arguments from GitHub Actions or SSH. The only remote operation string is exactly `update-console-caddy-route`.

`deploy/binance_console_caddy_route.py` is installed root-owned at `/usr/local/libexec/binance_console_caddy_route.py`; the only sudo wrapper is `/usr/local/sbin/binance-console-caddy-route`. A separate sudoers drop-in permits only this exact no-argument wrapper for `vps-deploy`. It does not grant shell, general sudo, arbitrary systemctl, Caddy CLI, file editing, or access to other services. The existing forced-command receiver accepts the existing `deploy-console` operation plus this one additional exact operation; all other SSH commands remain rejected. SSH global configuration, authorized-key forwarding restrictions, and the existing read-only VPS dispatcher are not changed.

The updater:
1. Requires root and a root-owned single-link regular `/etc/caddy/Caddyfile`; refuses symlinked or group/world-writable config directories.
2. Parses exactly one `paperharbor.duckdns.org` site block and refuses ambiguous, duplicated, or malformed route markers/handlers.
3. Manages only the marked `/console/` block. It can safely adopt the known existing unmarked static route, then uses fixed directives pointing at `/var/www/binance-console/current`; it inserts before the site's default SPA handler.
4. Creates a unique root-owned mode-0600 backup, writes a same-directory candidate, and runs `caddy validate` against that candidate before replacing the live Caddyfile. Validation failure never reloads Caddy.
5. Atomically replaces the Caddyfile, runs only `systemctl reload caddy`, checks Caddy active state, and probes the console HTML/JS, existing homepage, and public research endpoint through local HTTPS.
6. On reload or post-reload probe failure, atomically restores the backup, validates it, and reloads the restored configuration. It emits syslog audit records and serializes concurrent invocations with a root-owned lock.

The updater never edits the `:80` site, PaperHarbor's root, API deny rules, research/health routes, any trading configuration, database, or trading service. Backups are intentionally retained for manual audit and recovery.

### One-time host-side installation

After this PR is merged and reviewed, the receiver/helper upgrade is a separate one-time host operation. It does not modify Caddy configuration or reload Caddy. It:
- verifies both source files against pinned Git blob identities;
- atomically backs up and replaces only the existing root-owned console receiver;
- installs the root-owned helper and fixed wrapper;
- adds one separate sudoers drop-in for the exact wrapper and validates it with `visudo`;
- verifies the deploy account has no privileged group membership and no broad sudo grant.

Use the files from the merged protected `main` branch, not an unreviewed working tree. Because the VPS repository may contain local-only commits or files, do not pull, reset, clean, or overwrite that checkout. Stage the exact reviewed files separately, then run the upgrade script with those two file paths. The upgrade script prints `CONSOLE_CADDY_ROUTE_UPGRADE_INSTALLED` only after its checks pass. If the script fails, it attempts to restore the previous receiver and removes the new wrapper, helper, and sudoers drop-in. Inspect the backup and audit output before retrying.

After the one-time installation, the repository-owner can trigger the protected GitHub Environment workflow by commenting exactly `/update-console-caddy-route` on issue #189. The workflow requires the existing `vps-console-deploy` Environment approval, uses the existing dedicated `vps-deploy` SSH identity with strict host-key checking, probes that arbitrary SSH commands remain rejected, and sends only the fixed operation string. The workflow shares the console deployment concurrency group so it cannot race a signed static release.

Do not run the route workflow until the host-side upgrade has completed and has been independently checked. No SSH key or signing key is created, copied, or exposed by this feature. No new GitHub secret is required.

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



## Isolated research-console signed artifact pipeline

The separate workflow `.github/workflows/research-console-release.yml` validates the browser page and package tests on pull requests and main pushes. Its manual release mode is restricted to `main`, requires a successful `trader.yml` push run for the exact commit, and uses the protected `research-console-release` GitHub Environment.

The dedicated `deploy/package_research_console_release.py` packager scans the complete `research-console/` tree for symlinks, special files, source maps, and secret-like files, then stages exactly three allowlisted files: `index.html`, `app.js`, and `styles.css`. It passes that staging directory to the existing bounded package/signature implementation. README files, browser tests, and all other repository files are excluded. Tests inspect the generated gzip tar and assert the exact three-file payload, plus rejection of symlinks, source maps, and secret-like files.

The protected Environment requires `CONSOLE_RELEASE_SIGNING_PRIVATE_KEY` (Ed25519 PEM). The workflow uploads the signed bundle as a seven-day GitHub Actions artifact. **It does not SSH to the VPS, call any receiver, run a root installer, or activate a release.**

This is intentionally not a deployment workflow yet. The current console bootstrap creates `vps-deploy`, while the altcoin research deployment uses `altcoin-deploy`; the live VPS state and installed receiver/installer identities have not been verified as suitable for this page. Caddy routing remains separate and the Draft route updater is not activated. Any host bootstrap, account/key/sudoers changes, release activation, or Caddy update requires a separate exact-scope approval. PaperHarbor root page, research JSON endpoint, Paper API, PaperTrader, scheduler, database, and trading mode remain untouched.
