# Paper API authentication deployment notes

This document describes the deployment requirements for the owner-authenticated,
paper-only dashboard. It does not authorize live trading or production deployment.

## Required server configuration

The API refuses to start unless both `AUTH_PASSWORD_HASH` and
`AUTH_SESSION_SECRET` are present and valid.

- Generate the password hash on the server with a trusted local procedure.
  Use scrypt with parameters within the implementation's accepted bounds:
  `N=16384..65536` (power of two), `r=1..8`, `p=1..2`, a random salt
  of 16..64 bytes, and a 32..64 byte derived key. Encode salt and derived key
  as unpadded URL-safe Base64 in this format:
  `scrypt$N$r$p$salt_b64url$derived_key_b64url`.
- Generate the session secret as URL-safe Base64 text from at least 32
  cryptographically random bytes (for example, Python's
  `secrets.token_urlsafe(32)`). The application stores the UTF-8 text and
  requires at least 32 encoded bytes. Do not reuse the dashboard password,
  exchange credentials, or another application's secret.
- Store both values only in the server-side secret environment file or secret
  manager. Never commit them, paste them into issues/PRs, put them in command
  arguments, or print them to logs or terminal transcripts.
- Restrict the secret file to the service account and root (for example,
  owner root, group the dedicated API service group, mode 0640). Verify the
  actual service user/group before applying permissions.
- Back up secrets only through the approved encrypted backup process. Rotation
  invalidates existing sessions; plan for users to sign in again.

## Reverse proxy trust boundary

The supported topology for this configuration is a same-host reverse proxy
(Caddy) forwarding to an API bound only to `127.0.0.1`.

- Keep the API bound to loopback; do not expose port 8000 publicly.
- Uvicorn is configured with `proxy_headers=True` and
  `forwarded_allow_ips="127.0.0.1"`. Only the local proxy is trusted to
  supply forwarded scheme/client-address headers.
- Do not replace the trusted address with `*` or a public network range.
- Caddy must forward the original Host and HTTPS scheme. The browser-facing
  dashboard, API, and Origin must use the same HTTPS hostname.
- If the proxy is moved to a container or another host, stop and review the
  exact proxy source address and network isolation before changing the trust
  allowlist. Do not guess a subnet.
- Keep `API_ALLOWED_HOSTS` limited to the actual dashboard hostname and
  required loopback/test hosts. Do not add wildcard hosts.

## Required verification before enabling the hostname

From an approved test client, verify all of the following against the new
hostname before treating the deployment as ready:

1. HTTPS certificate validation succeeds and HTTP redirects to HTTPS.
2. The API is reachable only through the reverse proxy; direct public access
   to the API port is blocked.
3. A login request over HTTPS with the exact same-origin Origin succeeds;
   plain HTTP and a mismatched Origin are rejected.
4. The session cookie has Secure, HttpOnly, and SameSite=Lax attributes.
5. Private API reads and writes fail without authentication; writes also fail
   without a valid CSRF token.
6. Logout revokes the session. Restarting the single API worker invalidates
   in-memory sessions, requiring a fresh login.
7. Response headers include the approved Content-Security-Policy,
   X-Content-Type-Options, Referrer-Policy, Permissions-Policy, and HSTS
   policy. HSTS must be enabled only after HTTPS is confirmed for the hostname.
8. Login throttling uses the actual client address as observed through the
   trusted proxy. Confirm this with a controlled test and do not infer it from
   application unit tests alone.

## Runtime limitations

Sessions and failed-login limiter state are in memory. The service must remain
single-worker. A process restart clears sessions and limiter history. Multiple
workers or multiple API instances require a separately reviewed shared session
store and distributed rate limiter; do not simply increase the worker count.

This PR does not configure Caddy, DNS, TLS, systemd secrets, firewall rules,
or production deployment. Those changes require a separate reviewed plan and
explicit approval. The application remains paper-only.
