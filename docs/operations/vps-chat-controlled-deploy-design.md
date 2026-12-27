# Chat-controlled VPS deployment: design and acceptance plan

## Goal

Allow the repository owner to request an approved deployment in ChatGPT and have ChatGPT initiate a narrowly scoped GitHub Actions workflow that performs the deployment, verification, and (when safe) rollback. Routine deployment must not require the owner to open Termius or paste shell commands.

This document is a design only. It does not grant VPS permissions, install software, modify the VPS, change Caddy/systemd, or deploy application code.

## Current verified baseline

- GitHub Actions can reach the VPS through the dedicated `vps-admin-ro` SSH identity.
- The existing SSH forced-command dispatcher exposes only `health-summary`, `disk-check`, and `service-status`.
- The account has no sudo grant. Its SSH key is constrained against PTY, forwarding, and arbitrary shell commands.
- The read-only workflow runs only from `main` in the protected `vps-admin-readonly` environment.
- The current ChatGPT GitHub connection can read repository resources and create PR conversation comments as the repository owner, but it does not expose the GitHub Actions workflow-dispatch API.
- Production application files, Caddy, systemd, environment files, SQLite databases, and trading switches must remain untouched until a separately reviewed implementation is approved.

## ChatGPT-to-Actions trigger

Use the dedicated deployment-control issue #189 (https://github.com/2862133086-a11y/binance-ai-trader-v2/issues/189), not arbitrary repository issues or pull requests, as the narrow request channel. The issue currently has no listening workflow; comments on it do not deploy anything yet.

1. ChatGPT posts a strictly formatted command comment to that one fixed issue, using the connected GitHub account.
2. A workflow listening to `issue_comment: created` accepts a command only when all conditions match:
   - the issue number equals the dedicated control issue number;
   - the comment author is the exact repository owner login;
   - the comment is a top-level issue comment, not a PR comment;
   - the body matches one exact command grammar, with no free-form shell text;
   - the workflow definition is loaded from the default branch.
3. The workflow maps the command to a fixed operation and fixed artifact/revision. It never evaluates comment text as shell, a path, a URL, or an arbitrary ref.
4. The workflow uses a protected GitHub Environment and a dedicated deployment SSH identity. All host keys are pinned.
5. The workflow posts a concise result comment with run URL, deployed commit, validation outcome, and rollback outcome. It must not publish secrets, environment contents, private logs, or database data.

The trigger is a proposal until tested end-to-end. If the connector identity cannot reliably create the control comment or the repository settings do not permit the event, retain manual workflow dispatch as a fallback rather than adding a broad token.

## Deployment privilege model

Do not expand `vps-admin-ro` into a generic administrator.

Create a separate deployment identity only after the design and host-side bootstrap have been reviewed. It must have:
- no interactive shell, PTY, agent forwarding, TCP forwarding, X11 forwarding, or general sudo;
- a root-owned forced-command dispatcher;
- a tiny allowlist of fixed operations;
- root-owned wrappers with fixed paths and fixed argument vectors;
- strict artifact size, file-count, path traversal, symlink, ownership, and checksum validation;
- bounded execution time and output;
- append-only operation/result audit events without secrets or payload contents.

No operation may accept arbitrary commands, arbitrary service names, arbitrary filesystem paths, arbitrary environment files, or arbitrary systemd unit contents.

## First deployment scope: static frontend only

The first write-capable operation should be limited to deploying a built frontend artifact to a new, dedicated release directory for the new console.

- Build in GitHub Actions from an exact commit on `main`.
- Run frontend tests, dependency audit, and production build before transfer.
- Package only `frontend/dist`; reject symlinks, absolute paths, parent traversal, unexpected file types, excessive file counts, and oversized archives.
- Verify the artifact SHA-256 on both runner and VPS.
- Install into a versioned release directory and atomically update a dedicated `current` symlink.
- Preserve the previous release for rollback.
- Never overwrite the old website's document root or existing application checkout.
- Do not copy `.env`, source maps, private keys, API credentials, SQLite files, or runtime state into the artifact.

The exact destination and ownership must be selected from a fresh read-only host inventory. The previously observed `/var/www/binance-trader` path did not exist; do not assume it is safe to create without confirming parent ownership, Caddy access requirements, and disk headroom.

## Later operations require separate approval

The following are explicitly outside the first deployment operation and must not be bundled into it:

- Caddy site configuration, TLS issuance, reload, or routing changes;
- adding `trader.paperharbor.duckdns.org` to the backend Host allowlist;
- systemd unit changes, daemon reloads, or service restarts;
- backend code deployment or Python dependency changes;
- database migrations, database restore, or changes to runtime state;
- any change to paper execution settings or trading mode.

Each needs its own operation, exact file/unit allowlist, backup plan, preflight checks, validation, and rollback procedure. Existing old-site configuration must be preserved byte-for-byte.

## Required deployment transaction

1. **Preflight:** verify the exact main commit, clean/known release target, available disk, service health, current release, and expected host identity.
2. **Stage:** upload artifact into a non-public staging directory with restrictive ownership and permissions.
3. **Validate:** verify checksum, archive contents, size/count limits, and expected build manifest.
4. **Backup:** record the previous current-release target and retain it unchanged.
5. **Activate:** atomically switch only the new console's release pointer.
6. **Verify:** request the new site's static entry point and asset manifest; verify expected response status/content type and confirm the old site remains reachable.
7. **Rollback:** on failed verification, atomically restore the prior pointer. Do not remove prior releases automatically.
8. **Report:** record commit, artifact digest, timestamps, operation ID, checks performed, and final state.

A deployment must fail closed if the previous state cannot be identified, the target is unexpected, disk headroom is insufficient, artifact validation fails, or rollback cannot be guaranteed.

## Acceptance gates

### Repository and workflow
- Workflow runs only for the fixed control issue, exact owner identity, exact command grammar, and `main`.
- No `pull_request_target` or execution of untrusted PR code.
- `permissions` are least-privilege; no repository-wide write token is passed to the VPS.
- Workflow concurrency prevents overlapping deploy/rollback operations.
- Environment protection and audit retention are enabled.
- Tests cover malformed comments, wrong issue, wrong actor, extra arguments, duplicate requests, stale commits, and failure paths.

### VPS
- Dedicated deploy account has no sudo except individually reviewed fixed wrappers (prefer root-owned dispatcher invoking narrowly scoped root wrappers rather than broad sudo).
- Dispatcher and wrappers are root-owned and not writable by the deployment account.
- No SSH daemon configuration, existing administrator identity, existing key, or existing service is weakened.
- No read access to `auth.env`, runtime secrets, private keys, or application databases.
- Existing old-site document root, Caddyfile, API service, and trading state remain unchanged during the frontend-only stage.

### Trading safety
- `TRADING_MODE=paper` and `LIVE_TRADING_ENABLED=false` remain enforced.
- The deployment channel has no operation to enable live trading, inject exchange credentials, or submit real orders.
- No database or runtime state is copied into or overwritten by a frontend deployment.

## Explicit non-goals

- No arbitrary root shell or generic remote command.
- No direct production deployment from a pull-request branch.
- No automatic Caddy/systemd/backend/database changes in the first stage.
- No live trading.
- No deletion of old releases or backups as part of a routine deployment.
- No changes to SSH hardening in this task.

## Next implementation sequence

1. Create the dedicated control issue and prove ChatGPT can post the exact command comment.
2. Add and test the comment-triggered workflow in a non-mutating dry-run mode.
3. Design the host-side deployment dispatcher and static-frontend wrapper; review exact filesystem ownership and rollback behavior.
4. Add the new dedicated SSH key and protected environment only after the host-side acceptance plan is approved.
5. Perform one explicit, separately approved bootstrap action on the VPS. After that one-time setup, routine deployment should be initiated from ChatGPT without Termius.
6. Run a harmless test artifact through the entire channel before permitting a real frontend release.
