# Paper API owner authentication

The Paper API is single-process and owner-operated. Production startup now requires
both `AUTH_PASSWORD_HASH` and `AUTH_SESSION_SECRET`; missing or malformed values
cause a fail-closed startup before the paper runtime is constructed.

## Password hash format

`AUTH_PASSWORD_HASH` must use this exact encoding:

`scrypt$N$r$p$SALTB64URL$DIGESTB64URL`

- `N`: power of two from 16384 through 65536.
- `r=8`, `p=1`.
- Salt: 16 bytes, URL-safe Base64 without padding.
- Derived digest: 64 bytes, URL-safe Base64 without padding.

The application never logs either secret. Do not commit the password hash or
session secret to GitHub, paste them into issues, or include them in deployment
logs. Keep them in the server-only systemd EnvironmentFile with restrictive
permissions.

## Session controls

- Opaque random session cookie; server stores only an HMAC-derived lookup key.
- HttpOnly, Secure, SameSite=Lax, Path=/; eight-hour expiry.
- In-memory sessions are revoked on logout and invalidated by process restart.
- Five failed logins per client per fifteen-minute window; bounded client/session
  maps.
- All `/api/v1/*` routes deny by default, including unknown future routes.
- State-changing requests require exact HTTPS Origin and the session CSRF token.
- The API is intended to remain loopback-bound behind the HTTPS reverse proxy.

## Deployment prerequisites

Before deploying, verify the existing server EnvironmentFile parses using the
format above without printing its values. Keep the API blocked at the reverse
proxy until the authenticated API has been deployed and its login flow has been
verified. Never upload server EnvironmentFiles, databases, runtime state, or
backups to this repository.
