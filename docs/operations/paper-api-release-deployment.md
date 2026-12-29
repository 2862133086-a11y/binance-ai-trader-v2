# Paper API signed release and deployment contract

## Scope and current production state

This document describes the Paper API release path separately from the V3 research
installer and the static /console/ updater. It does not authorize or perform a
production change.

The last read-only VPS audit recorded:

- binance-paper-api.service runs as binance-trader, listens on loopback
  127.0.0.1:8000, and loads the two existing runtime/auth environment files.
- The live Caddy site is Caddy 2.11.9.
- /api, /api/*, and /healthz currently terminate in static 404 handlers.
- The live Caddy site has no reverse_proxy handler.
- /console/, the PaperHarbor homepage, and research/status static routes must remain intact.
- The running backend snapshot does not contain the newer Owner Auth implementation.
  The production Caddy and systemd configuration have not been changed by this work.

The /console/ Caddy updater in PR #232 only manages the static console route. It is
not a Paper API reverse-proxy installer and must not be used as one.

## Release file policy

deploy/paper_api_import_closure.py calculates the Python import closure rooted at
backend/api/server.py. The signed release contains exactly:

1. Every Python source file in that generated closure.
2. deploy/paper-api-import-closure.json, the canonical signed closure inventory.

The Paper API profile rejects any additional path, non-Python runtime file, secret,
database, virtual environment, log, backup, or runtime-data path. The closure inventory
is checked against the actual archive bytes and the generic Ed25519 manifest inventory.
The inventory document itself is removed before staging; only runtime backend Python
files are installed.

The scanner is intentionally conservative, not a proof against every possible Python
metaprogramming technique. It fails closed for supported dynamic import and dynamic
code-execution patterns. Any newly introduced dynamic loader, package entry point,
resource loader, or runtime file dependency requires a reviewed scanner/policy update
and adversarial tests before release.

The release builder reuses the existing generic signed bundle contract. The host
installer additionally applies the Paper API profile before it stages files. The
existing root-owned trust store and replay ledger remain separate from the release
contents. No dependency upgrade is performed by a release bundle. The API imports
Alpaca's market-data adapter at module load, so the existing pinned
websocket-client==1.9.2 dependency is part of the required Python environment even
when Alpaca credentials are absent; the adapter does not use brokerage/order APIs.

## Protected build and signing

.github/workflows/vps-paper-api-release.yml is manual (workflow_dispatch), only
runs from protected main, verifies the exact repository/workflow ref, and uses the
paper-api-release GitHub Environment. Before enabling it:

- Configure required reviewers on the paper-api-release Environment.
- Add PAPER_API_RELEASE_SIGNING_PRIVATE_KEY as an Environment secret, not a
  repository-wide secret.
- Keep this as the only workflow that can access that signing secret.
- Protect main and require the full CI/check suite.
- Retain the GitHub artifact and provenance attestation for audit.
- Configure required reviewers on the separate paper-api-deploy Environment.
- Add PAPER_API_DEPLOY_HOST, PAPER_API_DEPLOY_SSH_PRIVATE_KEY, and
  PAPER_API_DEPLOY_KNOWN_HOSTS as paper-api-deploy Environment secrets. The host
  key must be pinned; the workflow never runs ssh-keyscan.

The signed manifest binds the source commit and workflow run ID. The build job checks
both against its protected checkout and current run before uploading the artifact.
A downstream deploy job runs only when the workflow_dispatch input
confirm_production_deploy is explicitly set to true (default false), then waits for
the separate paper-api-deploy Environment approval and sends only that run's signed
bundle through the fixed SSH receiver.
The deploy job uses a fixed account and two exact commands; it has no shell, SCP,
port-forwarding, or arbitrary command capability. It prepares the release and then
requests activation, which health-checks and rolls back on failure. The workflow has
not been triggered and no host secrets or environment approvals have been configured.

## Host-side prepare and activation

The dedicated receiver is scripts/paper_api_release_receiver.py. It accepts only
these exact SSH original commands:

- prepare-paper-api: receives one bounded bundle on stdin and invokes only the
  no-argument root installer wrapper.
- activate-paper-api: accepts no input and invokes only the no-argument root
  activation wrapper.

The Paper API deploy account is separate from the console deploy account. Its fixed
paths are:

- Incoming bundle: /var/lib/binance-paper-api-deploy/incoming/bundle.tar
- Trusted Ed25519 keyring: /etc/binance-paper-api-deploy/trusted-keys.json
- Replay ledger: /var/lib/binance-paper-api-deploy/state/
- Versioned releases and current/pending pointers:
  /opt/binance-backend/releases/

deploy/binance_backend_installer.py verifies the trusted signature, exact Paper API
profile, archive safety, file hashes, replay identity, ownership and bounded sizes.
It stages a versioned release and publishes one pending symlink. It does not change
current, edit systemd, restart the API, or edit Caddy.

deploy/binance_paper_api_activate.py is a fixed root-only operation. It requires an
existing valid current release as a rollback baseline, atomically switches the
pointer, verifies the effective systemd WorkingDirectory/User/Group/ExecStart/
EnvironmentFiles contract, restarts only binance-paper-api.service, and checks the
loopback /healthz response for exactly {"status":"ok","mode":"paper_only"}. It then
checks that /api/v1/auth/session reports unauthenticated state and that the protected
login middleware returns 403 for an invalid Origin and 415 for a valid Origin with
text/plain content. These probes do not submit a password or mutate trading state.
On failure it restores the previous pointer and checks the previous service. It
refuses first activation without a rollback baseline.

The systemd template now points its working directory at
/opt/binance-backend/releases/current. deploy/paper_api_baseline.py can create the
initial rollback baseline by first verifying that the currently active service still
uses the expected old WorkingDirectory, Python entrypoint, service account and
runtime/auth EnvironmentFiles, then requiring a direct loopback /healthz response of
{"status":"ok","mode":"paper_only"} and copying every regular backend Python source
file from /opt/binance-ai-trader-v2/backend into a versioned, root-owned snapshot. Its
synthetic release identifier is content-derived; it is not claimed to be a Git commit.
The helper creates the initial current symlink but does not restart or stop a service,
edit systemd, read environment files, or touch Caddy.

Installing this template, creating the separate deploy account, installing
root-owned helpers/wrappers, adding a narrow sudoers drop-in, installing the
trusted public key, and creating the baseline are separate host-bootstrap
operations. None has been performed. The baseline helper itself changes the
release filesystem and creates current, so it also requires explicit production
approval before execution.

Before any production activation, the rollback baseline must be a complete,
readable snapshot of the currently running Paper API Python code, with its hashes
recorded and a valid release-name pointer. The existing VPS checkout has no Git
metadata and its exact commit is unknown; the content-derived snapshot is therefore
the rollback identity, not a guessed source commit.

## Caddy API reverse-proxy contract

The candidate route block is in deploy/caddy/paper-api-routes.caddy. Insert it
inside the existing paperharbor.duckdns.org site block before the generic static
file/SPA fallback. It intentionally uses handle, not handle_path, so the path
is preserved:

- /api and /api/* proxy to 127.0.0.1:8000.
- /healthz proxies to the same loopback API.
- No public listener is added for port 8000.
- No broad CORS rule or second authentication layer is introduced.
- Caddy's normal forwarded headers are used; the API trusts only its loopback proxy
  addresses (127.0.0.1 and ::1).

The route must be added without changing the PaperHarbor root, homepage fallback,
/console/, research/status static routes, or any :80 site. The API handlers must
win before the generic static fallback and must preserve the /api prefix.

Deployment order is security-critical: first deploy the authenticated Owner Auth API
while Caddy continues returning 404 for /api; verify the service directly on loopback,
including the expected unauthenticated 401/403/415 behavior and Paper-only health
response. Only after those checks pass may the API-only Caddy route be enabled. Never
expose the old unauthenticated production API through Caddy by installing the proxy
route first.

A future Caddy updater must be a separate fixed-operation helper. It must first
recognize the exact live API 404 handlers, reject ambiguous/duplicate handlers,
replace only those handlers, validate a same-directory candidate with caddy validate,
create a root-owned backup, atomically replace the Caddyfile, reload Caddy, and probe
the homepage, console, research JSON, /healthz, and authenticated API routes. Any
reload/probe failure must restore and revalidate the exact prior Caddyfile. The
current /console/ updater does not implement this API-specific contract.

## Pre-deployment gates

Before any production action is proposed:

1. Review and merge the release-policy/receiver/activation PR only after all CI checks
   and adversarial tests pass.
2. Configure the protected GitHub Environments and secrets.
3. Independently bootstrap the dedicated host account, root-owned helper package,
   exact sudoers wrappers, trusted public key and replay-state directory.
4. Snapshot and verify a rollback baseline of the currently running API.
5. Review the new systemd unit against the existing environment files and state paths.
6. Review the exact live Caddyfile and implement/test the API-only updater.
7. Confirm the API is still Paper-only and that no exchange private credentials are
   included in the bundle or exposed to the deploy account.
8. Obtain explicit approval for the host bootstrap, Caddy change, service restart and
   first production activation.

No step in this PR reads environment-file contents, changes production files,
restarts services, reloads Caddy, or calls a Binance order endpoint.
