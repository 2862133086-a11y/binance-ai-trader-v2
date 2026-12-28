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


## Isolated research-console artifact

`.github/workflows/research-console-release.yml` is the code-only release pipeline for the standalone altcoin research page. Its validation job runs the browser snapshot tests, installer/package tests, and static-scope checks. Manual release mode is restricted to the protected `main` ref, requires a successful `trader.yml` push run for the exact commit, and uses a separate protected GitHub Environment named `research-console-release`.

The manual release job invokes the existing bounded package builder with `--dist research-console`. In this invocation the archive root is the contents of `research-console/`; it does not include `frontend/dist`. The builder still requires `index.html`, rejects symlinks and special files, rejects source maps and secret-like files, caps file count and uncompressed bytes, signs the canonical manifest with Ed25519, and emits the same three-entry outer bundle contract understood by the installer. A targeted test opens the generated gzip tar and asserts that only the research-console source files are present.

The Environment must have required reviewers and exactly one release-signing secret for this build step:

- `CONSOLE_RELEASE_SIGNING_PRIVATE_KEY`: Ed25519 PEM private key. Never commit it, send it in chat, or install it on the VPS.

The workflow uploads the signed artifact to GitHub Actions for seven days. **It intentionally does not SSH to the VPS, invoke a receiver, run an installer, or activate a release.** This separation is deliberate: the existing console bootstrap creates a `vps-deploy` account, while the existing altcoin research deployment uses a different `altcoin-deploy` identity. Neither identity is assumed to be installed or safe to reuse for this page until the current host state has been independently checked.

A later deployment change must first establish a dedicated and verified receiver/installer path and confirm the live host state. Caddy routing remains separate; the Draft Caddy route updater is not activated by this workflow. Any root bootstrap, SSH authorization, sudoers change, directory creation, or Caddy update requires a separate exact-scope approval. PaperTrader, Paper API, scheduler, database, PaperHarbor root page, and trading mode are outside this artifact pipeline.


## Research-console-only signed artifact pipeline

The separate workflow `.github/workflows/research-console-release.yml` validates the browser page and installer tests on pull requests and main pushes. Its manual release mode is restricted to `main`, requires a successful `trader.yml` push run for the exact commit, and uses the protected `research-console-release` GitHub Environment.

The dedicated `deploy/package_research_console_release.py` packager scans the complete `research-console/` tree for symlinks, special files, source maps, and secret-like files, then stages exactly three allowlisted files: `index.html`, `app.js`, and `styles.css`. It passes that staging directory to the existing bounded package/signature implementation. README files, browser tests, and all other repository files are excluded. Tests inspect the generated archive and assert the exact three-file payload, plus rejection of symlinks, source maps, and secret-like files.

The protected Environment requires `CONSOLE_RELEASE_SIGNING_PRIVATE_KEY` (Ed25519 PEM). The workflow uploads the signed bundle as a seven-day GitHub Actions artifact. **It does not SSH to the VPS, call any receiver, run a root installer, or activate a release.**

This is intentionally not a deployment workflow yet. The current console bootstrap creates `vps-deploy`, while the altcoin research deployment uses `altcoin-deploy`; the live VPS state and installed receiver/installer identities have not been verified as suitable for this page. Caddy routing remains a separate change and the Draft route updater is not activated. Any host bootstrap, account/key/sudoers changes, release activation, or Caddy update requires a separate exact-scope approval. PaperHarbor root page, research JSON endpoint, Paper API, PaperTrader, scheduler, database, and trading mode remain untouched.
