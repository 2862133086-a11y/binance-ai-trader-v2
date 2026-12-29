# Binance V3 isolated research deployment

This deployment path is separate from the V2.2 altcoin research service. It is
manual-only and protected by the GitHub Actions environment
`vps-v3-research-deploy`. No workflow run is started by merging this code.

## What the first-time bootstrap creates

- `binance-v3-research`: non-login service account and private state directory.
- `binance-v3-deploy`: forced-command SSH deployment account.
- `/opt/binance-v3-research`: isolated source tree.
- `binance-v3-research.service`: isolated systemd unit, installed but disabled and not started.
- A V3-specific Ed25519 release verification key, receiver, installer, and
  exact-command sudoers.d rule.
- No edits to `sshd_config`, global sudoers, V2.2 services, PaperHarbor,
  Caddy, databases, or trading configuration.

The bootstrap refuses to overwrite pre-existing V3 components. It checks the
exact Git blob IDs of the receiver, installer, and systemd unit before
installing them. It also checks that the system Python already has
`websocket-client==1.9.2`.

## One-time prerequisites

1. Provision `/etc/binance-v3-research.env` out of band. It must be a root-owned regular file, mode `0640`, and contain exactly one
   `COINGECKO_DEMO_API_KEY=...` entry. The bootstrap assigns it to the new
   `binance-v3-research` group. Never put this key in Git, GitHub workflow
   logs, or chat.
2. Generate a dedicated Ed25519 signing keypair. Keep the private key outside
   the VPS; add its base64-encoded PEM as the protected GitHub environment
   secret `BINANCE_V3_SIGNING_PRIVATE_KEY_B64`. The public PEM is used only by
   the bootstrap.
3. Generate a dedicated SSH Ed25519 keypair for the deploy account. Add the
   private key as `BINANCE_V3_DEPLOY_SSH_PRIVATE_KEY`; supply the one-line
   public key to the bootstrap.
4. Configure the protected GitHub environment secrets:
   `BINANCE_V3_DEPLOY_HOST`, `BINANCE_V3_DEPLOY_USER` (exact value
   `binance-v3-deploy`), and `BINANCE_V3_DEPLOY_KNOWN_HOSTS`. Host keys must
   be verified out of band; do not disable strict host-key checking.

The bootstrap accepts only the signing public key and SSH public key as
arguments. It does not accept or print the CoinGecko secret.

## Deployment and acceptance

After the bootstrap has been explicitly approved and completed, run the
manual workflow from protected `main`. The workflow requires successful CI
for the exact commit, runs source/deployment boundary tests, signs a bounded
release, and transfers it through the forced SSH command.

The installer verifies the Ed25519 signature, canonical manifest, exact
26-file allowlist, archive and per-file hashes, run-ID replay protection, and
safe regular-file extraction. It stages and atomically exchanges only the V3
backend tree, starts only `binance-v3-research.service`, and waits up to 20
minutes for a fresh snapshot with:
- `runtime=v3_independent_research`;
- `market_cap_filter_status=passed`;
- research-only true; scoring, ranking, and trading all false;
- at least one successfully collected symbol.

If the release fails validation, the installer restores the previous V3
backend tree and attempts to restart the prior V3 service state. V2.2 is never
stopped or replaced.

## Explicit limits

The runtime is a research collector only. This deployment does not enable the
V3 scorer, ranking, alerts, dashboard publication, or trading. Historical
backtesting, out-of-sample validation, and Paper observation remain separate
gates before any future production-ranking discussion.
