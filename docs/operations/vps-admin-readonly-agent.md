# Read-only VPS administration agent

## Scope of this stage

This stage adds a fail-closed dispatcher and a manually triggered GitHub Actions workflow. It does **not** install anything on the VPS, change SSH configuration, grant sudo, restart services, deploy application code, or enable live trading.

The first-stage account is intended to be unprivileged. It receives no sudoers entry and no write access to the application, configuration, database, or deployment directories.

## Fixed operations

- `health-summary`: active-state summary for four hard-coded systemd units.
- `disk-check`: filesystem capacity for hard-coded paths only.
- `service-status`: selected systemd unit metadata only; it does not dump service logs or environment files.
- `journal-tail:<unit>`: last 50 lines for three hard-coded units only, with output truncation and common credential redaction.

Unknown commands, shell syntax, extra arguments, and unlisted units fail closed. The dispatcher uses fixed executable paths and argument arrays, never a shell. Every subprocess has a timeout and a minimal environment. Audit events record operation and result only, never command output or credentials.

## VPS installation design (not yet performed)

A future, separately reviewed bootstrap will:

1. Create a dedicated non-root account with a non-interactive password state and no sudo membership.
2. Install the dispatcher under a root-owned, non-writable path such as `/usr/local/libexec/vps_admin_dispatcher.py`.
3. Put the public key in a root-owned authorized-keys file with a forced command invoking the dispatcher and with PTY, agent forwarding, TCP forwarding, and X11 forwarding disabled.
4. Grant only the read access required for the listed status and journal queries. No application files, environment files, databases, or private keys are readable by this account.
5. Validate ownership, permissions, forced-command behavior, and rejection of shell commands before enabling GitHub access.

The bootstrap must not edit sshd configuration, existing accounts, existing authorized keys, sudoers, Caddy, systemd units, production application files, or trading environment files.

## GitHub configuration (after VPS-side acceptance)

Create a GitHub Environment named `vps-admin-readonly`. Store these as environment secrets:

- `VPS_ADMIN_HOST`: VPS DNS name or IPv4 address.
- `VPS_ADMIN_USER`: dedicated read-only account name.
- `VPS_ADMIN_SSH_KEY`: private key dedicated to this read-only account only.
- `VPS_ADMIN_KNOWN_HOSTS`: independently verified host-key line(s) for the VPS.

Do not reuse the Ubuntu administrator key, the existing `binance-deploy` key, or any trading/API credential. Do not put private keys in repository files or ordinary workflow variables. The workflow pins host identity with `StrictHostKeyChecking=yes`, accepts only enumerated inputs, and runs only when dispatched against the protected default branch (`main`).

Environment branch restrictions and reviewer settings should be configured before adding credentials. The workflow has no deployment or mutation operation.

## Acceptance gates

1. Review this code and its CI results.
2. Review a separate, minimal VPS bootstrap plan before executing it.
3. Verify the account has no sudo and cannot obtain a shell, PTY, forwarding, or arbitrary command execution.
4. Run only the read-only workflow and verify expected output and audit events.
5. Keep all production trading safeguards unchanged: paper-only mode, live trading disabled, paper runtime execution disabled, and the unified 200 USDT simulation account.

Mutating operations (deploy, restart, rollback) are intentionally excluded from this stage and require a separate design, explicit approval, protected GitHub Environment, and their own narrowly scoped server-side wrappers.
