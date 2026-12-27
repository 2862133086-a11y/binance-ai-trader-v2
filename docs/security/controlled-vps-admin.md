# Controlled VPS Administration Design

Status: design only; no VPS configuration or production service has been changed.

## Goals

Provide an auditable, least-privilege management path for the VPS while keeping production trading paper-only. ChatGPT may prepare and request a named operation, but it must never receive a root shell, root password, SSH private key, or unrestricted sudo.

## Non-goals

- No unrestricted SSH or interactive shell for automation.
- No arbitrary command, script, path, environment-variable, or systemd-unit arguments from workflow inputs.
- No automatic live trading, order placement, API-key changes, firewall changes, user/SSH-key changes, database deletion, or backup deletion.
- Do not modify the existing `binance-deploy` connectivity-only account or its forced command.
- Do not alter production services, Caddy, systemd units, `.env`, `auth.env`, databases, or data directories during the design phase.

## Architecture

1. A new dedicated SSH identity and account are used only for administration. Keep the existing connectivity-check identity separate.
2. The account has a forced command dispatcher, no interactive shell, no PTY, no TCP/agent/X11 forwarding, and no user-controlled command path.
3. The dispatcher accepts only a small, fixed set of operation IDs. It parses `SSH_ORIGINAL_COMMAND` as an exact token; it never evaluates it with a shell and never accepts arbitrary arguments.
4. Root-owned, non-writable wrapper programs implement each operation. A narrow sudoers file grants only exact wrapper paths, with no wildcard command arguments and no general shell/interpreter access.
5. GitHub Actions workflows are manually dispatched with enum/choice inputs only. They use a dedicated GitHub Environment, pinned SSH host keys, least-privilege workflow permissions, strict timeouts, and bounded output.
6. Read-only operations and mutating operations use separate GitHub Environments and, where practical, separate SSH keys. Mutating operations require a GitHub Environment approval before secrets become available.
7. Each operation writes a structured audit record containing timestamp, GitHub run ID, authenticated account/key identity, operation ID, result code, and a sanitized summary. Never log secrets or full environment dumps.

## Initial operation allowlist

### Read-only, first rollout

- `health-summary`: service and application health summary, with secrets and private configuration values excluded.
- `disk-check`: filesystem capacity and inode summary.
- `service-status`: status of a hard-coded, reviewed list of services only.
- `journal-tail`: bounded recent logs for an explicit hard-coded service allowlist, with credential/token redaction and output-size limits.

The first rollout must not include arbitrary file reads, arbitrary journal unit names, arbitrary paths, or arbitrary systemctl arguments.

### Mutating operations, later rollout only

Possible future operations, each separately reviewed and approved:

- Restart one explicitly named non-trading helper service.
- Run a fixed deployment procedure from a verified immutable artifact after CI passes.
- Roll back to a previously verified immutable artifact.

Do not add a generic `run-command`, shell, Python, bash, sudo, editor, package-manager, or arbitrary systemctl operation.

## Approval and workflow rules

- Read-only workflow: manual dispatch, fixed operation choices, dedicated read-only environment.
- Mutating workflow: separate manual dispatch, GitHub Environment with required reviewers, and explicit operation-specific confirmation input.
- Privileged workflows must run only from the protected default branch; never check out or execute pull-request code on the VPS.
- Pin third-party Actions to full commit SHAs; set minimal `permissions`; serialize administration with concurrency groups; set job and SSH timeouts.
- Verify the VPS host key against a pinned known_hosts value. Do not use `StrictHostKeyChecking=no`.
- Treat workflow inputs, repository content, logs, and downloaded artifacts as untrusted. Verify artifact digest and provenance before deployment.
- Never expose SSH keys, environment secrets, API credentials, or private configuration in logs or artifacts.

## Server-side controls

- Preserve the current connectivity-only account and workflow unchanged.
- Create a separate unprivileged admin account only after a VPS inventory and explicit user approval.
- Keep the dispatcher and wrappers owned by root and not writable by the admin account.
- Use exact sudoers entries validated with `visudo -cf`; do not grant `ALL`, shells, interpreters, editors, package managers, or wildcard arguments.
- Disable forwarding and PTY for the admin SSH key/account; use a forced command and strict key restrictions.
- Apply operation-specific timeouts, output caps, locking, input validation, and fail-closed behavior.
- Keep root SSH login disabled; the automation account must not authenticate as root.
- Do not assume the existing proxy topology, service names, or file paths. Inventory and verify them on the VPS before defining any allowlist.

## Rollout gates

1. **Inventory only:** inspect SSHD effective settings, account/key restrictions, sudoers, service identities, service names, filesystem permissions, logging, and current production state. No changes.
2. **Design review:** confirm exact read-only operation definitions, output redaction, audit location, and GitHub Environment protection.
3. **Read-only implementation:** install the separate account/dispatcher/wrappers and workflow only after approval; test invalid commands, shell/PTY/forwarding denial, and privilege boundaries.
4. **Read-only acceptance:** prove that the automation can perform only the approved read-only operations and cannot read secrets or write production files.
5. **Mutating operations:** design and approve one operation at a time. Require environment approval and verify backup/rollback before any production change.

## Mandatory trading safeguards

- Keep `TRADING_MODE=paper`, `LIVE_TRADING_ENABLED=false`, `PAPER_RUNTIME_EXECUTE=false`, and the existing authorization state unchanged.
- Keep the unified 200 USDT paper portfolio and independent risk controls unchanged.
- The administration channel must not provide a route to enable live trading or bypass risk controls.
- No deployment or restart of trading services until the user explicitly approves the exact change and the relevant paper-only tests pass.

## Current state

The existing GitHub Actions SSH workflow is a connectivity-only check using the restricted `binance-deploy` account and expects the response `VPS_SSH_CONNECTIVITY_OK`. It is not an administration channel. This design intentionally leaves it unchanged.

The next step is a read-only VPS inventory. No new VPS account, sudoers rule, SSH key, forced command, or production workflow should be installed before that inventory and a separate explicit approval.
