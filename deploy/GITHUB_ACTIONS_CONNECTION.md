# GitHub Actions → VPS connection setup

This workflow is intentionally **connectivity-only**. It runs only by manual dispatch, uses the `vps-connection` GitHub Environment, and executes the harmless remote command `true`. It does not upload code, run a deployment script, restart systemd, edit Caddy, or change trading flags.

## 1. Create the GitHub Environment

In the repository, open **Settings → Environments → New environment** and create:

`vps-connection`

Configure required reviewers if the repository plan supports environment protection. Restrict deployment branches to the reviewed default branch / approved security branch as appropriate.

## 2. Add Environment secrets

Add these four secrets to the `vps-connection` environment. Never put their values in source code, issues, pull requests, or chat.

| Secret | Value |
|---|---|
| `DEPLOY_HOST` | VPS hostname or IPv4 address |
| `DEPLOY_USER` | Dedicated non-root deployment account |
| `DEPLOY_SSH_KEY` | Private key for that dedicated account |
| `DEPLOY_KNOWN_HOSTS` | Verified SSH host-key line(s), obtained independently from the VPS |

Do not use the root account, a personal SSH key, password authentication, or an unverified `ssh-keyscan` result as the trust anchor. Verify the VPS host-key fingerprint through the cloud console or another trusted channel before storing the known-hosts line.

## 3. Server-side prerequisite

The matching public key must be installed for a dedicated, non-root account. Before any deployment capability is added, configure a forced-command restriction so this key cannot open a shell, forward ports, create tunnels, or run arbitrary commands. The forced command should initially permit only a reviewed, read-only connectivity check. Do not grant passwordless unrestricted sudo.

The actual deployment helper, its ownership and permissions, file allowlist, backup/rollback behavior, and systemd restart policy will be reviewed in a separate change. Do not install a general-purpose deploy key or authorize deployment based on this connectivity workflow.

## 4. Run the check

Open **Actions → VPS SSH Connectivity Check → Run workflow**, select `verify-ssh`, and run it only after the server account and GitHub Environment secrets have been configured.

A successful result proves only that GitHub Actions authenticated to the configured SSH endpoint. It does not prove deployment readiness.

## Safety invariants

- API remains bound to loopback; do not open port 8000 or change Caddy routing here.
- Never transfer `auth.env`, API keys, password hashes, databases, runtime state, research history, or backups to GitHub.
- Preserve the existing SQLite files, lease/history data, research data, and virtual environment.
- Keep `LIVE_TRADING_ENABLED=false`, `TRADING_MODE=paper`, and existing paper execution controls unchanged.
- No production deployment is authorized by running this check.
