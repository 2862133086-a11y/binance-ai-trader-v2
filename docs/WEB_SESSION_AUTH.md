# Paper web-session authentication

The Paper console no longer accepts API keys. Configure web accounts on the server before exposing the API.

## Environment

Set these variables in the backend service's protected environment file (owner-readable only):

- `PAPER_WEB_USERS`: JSON object keyed by login name. Each account contains a PBKDF2 password hash, an explicit role list, and a stable `operator_id`.
- `PAPER_SESSION_DB`: SQLite session database path. Defaults to `var/paper-sessions.sqlite3`.
- `PAPER_SESSION_TTL_SECONDS`: session lifetime in seconds (300 to 604800); defaults to 28800.

Example structure (replace the placeholder with a generated hash; do not store plaintext passwords):

```json
{
  "paper-admin": {
    "password_hash": "pbkdf2_sha256$600000$<32-hex-salt>$<64-hex-digest>",
    "roles": ["reader", "admin", "operator", "alert_operator", "research_admin"],
    "operator_id": "paper-admin"
  },
  "paper-viewer": {
    "password_hash": "pbkdf2_sha256$600000$<32-hex-salt>$<64-hex-digest>",
    "roles": ["reader"],
    "operator_id": "paper-viewer"
  }
}
```

Generate a password hash interactively from the repository root:

```bash
python -c 'from getpass import getpass; from backend.api.session_auth import hash_password; print(hash_password(getpass("New console password: ")))'
```

Do not pass the plaintext password as a command-line argument. Keep the environment file out of Git, restrict its permissions (for example, `chmod 600`), and back up the session database securely.

## Roles

- `reader`: dashboard and read-only Paper data.
- `operator`: pause/resume and simulated emergency close.
- `admin`: operator access plus alert and research administration.
- `alert_operator`: alert audit actions.
- `research_admin`: named research approvals.

Assign only the minimum roles required. Every account must have a unique, stable `operator_id` for audit attribution.

## Session security

The browser receives an opaque `__Host-paper_session` cookie with `Secure`, `HttpOnly`, `SameSite=Strict`, and `Path=/`. The server stores only the SHA-256 digest of the session token. State-changing requests require a session-bound CSRF token; the token is rotated when an existing session is restored. Logout revokes the server-side session.

The backend must be served through HTTPS. Do not deploy with a plaintext HTTP public endpoint. An empty `PAPER_WEB_USERS` configuration deliberately fails closed: nobody can log in.

## Rollout

Do not replace the production API until session accounts have been provisioned, the complete test suite passes, the HTTPS reverse proxy is verified, and login/logout/role/CSRF smoke tests pass. This change is Paper-only and must never be configured with live-trading credentials.
