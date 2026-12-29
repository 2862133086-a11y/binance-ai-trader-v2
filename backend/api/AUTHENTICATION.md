# Paper API owner authentication

The production API entry point is a single-process, owner-operated Paper console.
It starts with exactly one Uvicorn worker. Production startup requires both
`AUTH_PASSWORD_HASH` and `AUTH_SESSION_SECRET`; missing or malformed values
stop startup before the Paper runtime is constructed.

## Password hash

`AUTH_PASSWORD_HASH` uses this format:

`scrypt$N$r$p$SALTB64URL$DIGESTB64URL`

- `N`: power of two from 16384 through 32768.
- `r=8`, `p=1`.
- Salt: 16–64 bytes, URL-safe Base64 without padding.
- Derived digest: 32–64 bytes, URL-safe Base64 without padding.

Generate the hash offline with a cryptographically random salt. Do not put the
password, password hash, or session secret in Git, GitHub issues, logs, or chat.
Keep the two environment variables in the server-only systemd EnvironmentFile
with restrictive permissions. The application never logs their values.

## Session and request controls

- Login request bodies are capped at 8 KiB, including streamed/chunked bodies.

- Random opaque session cookie; only an HMAC-derived nonce lookup is retained.
- HttpOnly, Secure, SameSite=Lax, Path=/; default eight-hour lifetime.
- Logout revokes the server-side session. Process restart invalidates all
  sessions; the owner must sign in again.
- Sessions are held in bounded process memory (maximum eight). Login failures
  are held in a bounded in-memory limiter (five failures per client per
  fifteen-minute window); process restart resets that limiter.
- The production server is intentionally single-worker. Do not increase
  Uvicorn workers without first replacing the in-memory session and login
  limiter stores with shared, atomic storage.
- Every `/api/v1/*` route is authenticated by default, including unregistered
  future routes. Only login and session-status discovery are public.
- State-changing requests require the configured exact HTTPS Origin and the
  session CSRF token. Cookie-authenticated API responses are marked no-store.
- `API_WRITE_ALLOWED_ORIGIN` must be an HTTPS origin only (scheme + host +
  optional port; no path, query, or fragment).
- `API_TRUSTED_PROXY_IPS` is a comma-separated list of exact proxy IP addresses
  (default `127.0.0.1,::1`). `X-Forwarded-For` is used only when the direct peer
  matches this list; the rightmost valid address is selected. Direct clients
  cannot choose their own login-rate-limit identity by sending that header.
  Before deployment, verify the actual reverse-proxy configuration does not
  pass client-supplied forwarded headers. If a CDN or another proxy is in front
  of Caddy, verify that trusted-proxy chain separately.
- The API remains loopback-bound behind the HTTPS reverse proxy.

## Deployment

Before deployment, verify the existing server EnvironmentFile contains valid
values without printing them. Keep the API blocked at the reverse proxy until
the authenticated API is deployed and its login flow and security headers are
verified. Never upload server EnvironmentFiles, databases, runtime state, or
backups to this repository. Deployment, service restart, and environment-file
changes require separate explicit approval.
