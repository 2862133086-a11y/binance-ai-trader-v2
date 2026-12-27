# Read-only VPS administration agent

## Scope of this stage

This stage adds a fail-closed dispatcher and a manually triggered GitHub Actions workflow. It does **not** install anything on the VPS, change SSH configuration, grant sudo, restart services, deploy application code, or enable live trading.

The first-stage account is intended to be unprivileged. It receives no sudoers entry and no write access to the application, configuration, database, or deployment directories.

## Fixed operations

- `health-summary`: active-state summary for four hard-coded systemd units.
- `disk-check`: filesystem capacity for hard-coded paths only.
- `service-status`: selected systemd unit metadata only; it does not dump service logs or environment files.

Unknown commands, shell syntax, extra arguments, and unlisted units fail closed. The dispatcher uses fixed executable paths and argument arrays, never a shell. Every subprocess has a timeout and a minimal environment. Audit events record operation and result only, never command output or credentials.

## VPS installation design (not yet performed)

A future, separately reviewed bootstrap will:

1. Create a dedicated non-root account with no sudo membership and a cryptographically random, undisclosed password hash. The account is not marked locked, because OpenSSH may reject public-key authentication for locked accounts; the plaintext random password is discarded immediately.
2. Install the dispatcher under a root-owned, non-writable path such as `/usr/local/libexec/vps_admin_dispatcher.py`.
3. Put the public key in a root-owned authorized-keys file with a forced command invoking the dispatcher and with PTY, agent forwarding, TCP forwarding, and X11 forwarding disabled.
4. Grant only the read access required for the listed status queries. Do not add the account to `systemd-journal` or any group that grants broad log access. No application files, environment files, databases, logs, or private keys are readable by this account.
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

## Reviewed bootstrap script

The proposed one-time bootstrap is `scripts/bootstrap-vps-admin-readonly.sh`. It accepts only a local dispatcher file and one Ed25519 public-key file. It verifies the dispatcher SHA-256 against the reviewed commit, validates the public key, refuses to overwrite an existing account or dispatcher, creates only the dedicated `vps-admin-ro` account, assigns an undisclosed high-entropy random password hash (so the account is not marked locked and key authentication remains possible), installs the dispatcher root-owned, and installs a root-owned forced-command authorized-keys file.

It does not edit `sshd_config`, reload/restart SSH, touch existing accounts or keys, create sudoers entries, change systemd units, or modify application/configuration/data files. It has a failure trap that attempts to remove only the newly created account and dispatcher. Review the script itself before execution; a successful script message is not a substitute for SSH acceptance tests.

The bootstrap deliberately does not create GitHub secrets. The account is not password-locked because OpenSSH may reject public-key authentication for locked accounts; instead, it receives a cryptographically random password whose plaintext is discarded immediately. First verify, from a separate SSH session, that the dedicated public key can invoke each of the three fixed operations and that attempts to request a shell, PTY, forwarding, or an unlisted command are rejected. Do not change global SSH settings to make the account work.

After local acceptance, create the protected GitHub Environment and add the dedicated private key and independently verified host key. Keep the private key off the repository and out of ChatGPT.
