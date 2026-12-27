# Backend deployment security contract

Status: design and review document only. This document does not authorize a VPS bootstrap, sudoers change, service restart, backend deployment, Caddy change, or production traffic switch.

## 1. Scope and invariants

The backend deployment channel must be independent from the static console channel.

Hard invariants:

- Keep the trading system paper-only. A deployment must not change trading mode, account credentials, API keys, risk limits, databases, or exchange permissions.
- Do not change SSH daemon configuration, global sudoers, cloud-init, or the existing `vps-deploy` account's unrelated permissions.
- Do not modify Caddy or expose the API publicly as part of backend deployment.
- Do not overwrite the live application tree in place.
- Do not accept a caller-supplied path, shell fragment, service name, environment file, or arbitrary command.
- The only service that a future backend installer may restart is `binance-paper-api.service`, and only after a separately approved deployment.
- Existing frontend releases and the PaperHarbor site must remain untouched.

## 2. Proposed release contract

A backend release should be a bounded, signed archive with exactly three top-level regular files:

- `manifest.json`
- `manifest.sig`
- `backend.tar.gz`

The canonical JSON manifest should identify:

- immutable Git commit SHA and workflow run ID;
- UTC build timestamp;
- SHA-256 digest of the compressed artifact;
- exact file count and total uncompressed bytes;
- an explicit deployment contract/version identifier.

The signature should be Ed25519 over the exact canonical manifest bytes. The server must use a root-owned public key, verify the signature before parsing or extracting the artifact, then verify the artifact digest and all manifest limits.

Do not put secrets, runtime environment files, credentials, databases, caches, virtual environments, logs, or user data in the artifact. Dependencies must be locked and installed into a release-specific environment or an explicitly reviewed immutable dependency location. A deployment must not silently upgrade system Python or global packages.

## 3. Receiver and privilege boundary

A future receiver should:

1. Be invoked only through an SSH forced command; disable PTY, forwarding, agent forwarding, and user rc processing.
2. Accept one fixed command token and read the bundle only from stdin.
3. Write to one fixed incoming filename using no-follow/exclusive creation, strict size limits, fsync, and atomic handoff.
4. Reject unexpected environment variables or command arguments where practical.
5. Invoke one root-owned, checksum-pinned wrapper with no caller-controlled arguments.
6. Never grant a shell, arbitrary sudo, arbitrary systemctl, arbitrary path access, or arbitrary file-write capability.

The root installer must be a separate program from the console installer. Its fixed write allowlist should be limited to a dedicated backend release root and narrowly defined service integration files, if any are separately approved. It must not be able to write to `/etc`, arbitrary `/opt` paths, Caddy configuration, SSH configuration, or trading state.

Any new root helper, sudo rule, account/key change, or service permission requires explicit review and approval before installation.

## 4. Filesystem and archive validation

Before extraction:

- Require a regular incoming bundle owned by the expected deploy identity, with exact mode and link count.
- Reject symlinks, hard links, devices, FIFOs, sparse/special entries, duplicate names, absolute paths, traversal components, backslashes, NULs, overlong paths, and unexpected top-level entries.
- Reject path collisions such as a regular file `a` together with `a/b`.
- Enforce compressed size, uncompressed size, member count, per-file size, and total byte limits.
- Extract with exclusive no-follow file creation into a fresh staging directory under the dedicated release filesystem.
- Ignore archive ownership and permissions; assign reviewed fixed ownership and modes after extraction.
- Reject secret-like files, runtime configuration, databases, bytecode caches, virtual environments, and untracked build outputs.

The installer should verify every extracted file against the signed manifest's inventory, not only aggregate counts and a digest of the compressed tarball.

## 5. Activation, health checks, and rollback

A safe transaction should:

1. Acquire an exclusive lock with robust stale-lock handling.
2. Verify the current release pointer is either absent or resolves inside the dedicated release root.
3. Stage and validate the complete new release without changing the live pointer.
4. Run non-mutating preflight checks, including Python syntax/import checks and dependency lock consistency.
5. Atomically switch a dedicated `current` pointer.
6. Restart only `binance-paper-api.service` through a fixed, root-owned operation.
7. Verify service active state, loopback-only listener, `/healthz`, and the expected CSRF rejection/acceptance matrix.
8. If any check fails, atomically restore the prior pointer, restart the same service, and verify recovery.
9. Retain a bounded number of releases and audit the commit, run ID, result, and rollback outcome without logging secrets.

The transaction must report failure if rollback or post-rollback health verification fails. A successful systemd restart alone is not a deployment success.

## 6. Required automated test matrix

| Area | Positive case | Negative/adversarial cases |
|---|---|---|
| Bundle envelope | Exact expected entries | Extra, missing, duplicate, link, oversized entry |
| Signature | Valid Ed25519 signature | Wrong key, altered manifest, truncated signature |
| Manifest | Canonical schema and valid types | Unknown fields, bool-as-int, malformed SHA/commit/time, noncanonical JSON |
| Artifact digest | Exact digest | One-byte mutation |
| Paths | Nested ordinary files | Absolute path, `..`, backslash, NUL, duplicate, file/directory collision |
| File types | Regular files/directories | Symlink, hard link, FIFO, device, sparse/special entry |
| Resource bounds | Within all limits | Too many entries, decompression bomb, oversized file/total |
| Extraction | Fresh isolated staging | Pre-existing target, symlinked parent, permission failure |
| Concurrency | One installer wins lock | Simultaneous install, stale lock, lock path symlink |
| Activation | Atomic pointer switch | Pointer outside release root, interrupted activation |
| Service | Fixed API service healthy | Restart failure, wrong listener bind, health timeout |
| CSRF | Same-origin JSON write passes policy | Missing/wrong Origin, cross-site metadata, form/missing content type |
| Rollback | Previous release restored and healthy | Rollback failure, old release missing/corrupt |
| Isolation | Only allowlisted backend paths touched | Attempt to touch frontend, Caddy, SSH, env files, DB, trading mode |

Tests must use temporary directories and mocked service operations. They must never require root, connect to the VPS, or invoke real systemd, Caddy, SSH, or exchange APIs.

## 7. Deployment acceptance gates

A backend release is not eligible for production deployment until all of the following are true:

- Security review of the receiver, installer, bootstrap, sudo rule, and exact checksums is complete.
- Unit and adversarial tests pass in CI.
- A harmless signed test bundle has passed through an isolated test target.
- The deployed backend commit is confirmed on the VPS.
- The CSRF probe matrix returns the expected status codes on the actual running service.
- A separate explicit approval names the exact commit, target paths, service restart, and rollback procedure.

Until those gates and approvals are satisfied, continue code review and CI-only work. Do not deploy backend code, alter Caddy, or change production service state.


## 8. Trusted-key and replay state format

The CI-only trust module `deploy/backend_release_trust.py` defines the following installer contract; it is not itself an installer and is not wired to the receiver until the root installer is separately implemented and reviewed.

- Trust file: `/etc/binance-backend-deploy/trusted-keys.json`, regular file, root-owned, mode `0600`, single hard link, canonical UTF-8 JSON, bounded to 64 KiB.
- Schema: `binance-backend-trust-v1`; `keys` maps the first 16 lowercase hex characters of SHA-256(raw Ed25519 public key) to the 32-byte public key encoded as 64 lowercase hex characters.
- Rotation: temporarily include old and new key IDs; after the new signer is verified in an approved release, remove the old key in a separately reviewed trust-store update. Unknown, duplicate, malformed, or mismatched keys fail closed.
- Replay state directory: `/var/lib/binance-backend-deploy/state`, root-owned mode `0700`; lock and ledger files are regular root-owned mode `0600`, no symlinks or hard links.
- A workflow run ID is globally single-use in this ledger, even if a later bundle claims a different commit or key. The ledger is updated under an exclusive file lock using fsync and atomic replacement. Corruption or capacity exhaustion rejects new releases rather than pruning old IDs.
- The verifier consumes the run ID only after signature and manifest verification succeeds, and before any future extraction or activation.

The keyring and replay ledger are currently library-level controls with temporary-directory tests. No trust file, replay directory, installer, sudo rule, SSH key, or VPS state has been created or modified.
