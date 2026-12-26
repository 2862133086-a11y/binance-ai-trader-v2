"""Secure server-side web sessions for the Paper console."""
from __future__ import annotations
import hashlib, hmac, json, os, re, secrets, sqlite3, time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

_USERNAME = re.compile(r"^[A-Za-z0-9_.@-]{1,64}$")
_ROLES = {"reader", "operator", "admin", "alert_operator", "research_admin"}
_DUMMY_PASSWORD_HASH = "pbkdf2_sha256$600000$" + ("00" * 16) + ("00" * 32)

def hash_password(password: str, *, iterations: int = 600_000) -> str:
    if not isinstance(password, str) or not 12 <= len(password) <= 1024:
        raise ValueError("password must contain 12 to 1024 characters")
    if isinstance(iterations, bool) or not 300_000 <= iterations <= 2_000_000:
        raise ValueError("iterations outside permitted range")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return "pbkdf2_sha256$%d$%s$%s" % (iterations, salt.hex(), digest.hex())

def _verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, raw_iterations, salt_hex, digest_hex = encoded.split("$", 3)
        iterations, salt, expected = int(raw_iterations), bytes.fromhex(salt_hex), bytes.fromhex(digest_hex)
        if algorithm != "pbkdf2_sha256" or not 300_000 <= iterations <= 2_000_000 or len(salt) != 16 or len(expected) != 32:
            return False
        return hmac.compare_digest(hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations), expected)
    except (ValueError, TypeError, AttributeError):
        return False

def _valid_hash_shape(encoded: str) -> bool:
    try:
        algorithm, raw_iterations, salt_hex, digest_hex = encoded.split("$", 3)
        return algorithm == "pbkdf2_sha256" and 300_000 <= int(raw_iterations) <= 2_000_000 and len(bytes.fromhex(salt_hex)) == 16 and len(bytes.fromhex(digest_hex)) == 32
    except (ValueError, TypeError):
        return False

@dataclass(frozen=True)
class WebIdentity:
    username: str
    roles: frozenset[str]
    operator_id: str

class SessionAuth:
    """SQLite-backed opaque sessions; only token digests are persisted."""
    def __init__(self, database_path: str, users: Mapping[str, Mapping[str, object]], *, session_ttl_seconds: int = 28800, cookie_name: str = "__Host-paper_session"):
        if not isinstance(database_path, str) or not database_path:
            raise ValueError("session database path is required")
        if isinstance(session_ttl_seconds, bool) or not 300 <= session_ttl_seconds <= 604800:
            raise ValueError("session TTL must be between 5 minutes and 7 days")
        if cookie_name != "__Host-paper_session":
            raise ValueError("production session cookie must use the __Host- prefix")
        if not isinstance(users, Mapping) or len(users) > 100:
            raise ValueError("at most 100 web users may be configured")
        self.users = {}
        for username, item in users.items():
            if not isinstance(username, str) or not _USERNAME.fullmatch(username) or not isinstance(item, Mapping):
                raise ValueError("invalid web user")
            password_hash, roles = item.get("password_hash"), item.get("roles")
            operator_id = item.get("operator_id", username)
            if not isinstance(password_hash, str) or not _valid_hash_shape(password_hash):
                raise ValueError("web user requires a valid PBKDF2 password_hash")
            if not isinstance(roles, list) or not roles or any(role not in _ROLES for role in roles) or len(set(roles)) != len(roles):
                raise ValueError("web user roles are invalid")
            if not isinstance(operator_id, str) or not _USERNAME.fullmatch(operator_id):
                raise ValueError("invalid operator_id")
            self.users[username] = {"password_hash": password_hash, "roles": frozenset(roles), "operator_id": operator_id}
        self.database_path, self.session_ttl_seconds, self.cookie_name = database_path, session_ttl_seconds, cookie_name
        if database_path != ":memory:":
            parent = Path(database_path).parent
            parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(parent, 0o700)
        self._initialize()
        if database_path != ":memory:":
            os.chmod(database_path, 0o600)

    @classmethod
    def from_environment(cls):
        try:
            users = json.loads(os.getenv("PAPER_WEB_USERS", "{}"))
        except (TypeError, json.JSONDecodeError):
            raise ValueError("PAPER_WEB_USERS must be a JSON object of password hashes") from None
        return cls(os.getenv("PAPER_SESSION_DB", "var/paper-sessions.sqlite3"), users, session_ttl_seconds=int(os.getenv("PAPER_SESSION_TTL_SECONDS", "28800")))

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA journal_mode=WAL")
        try:
            yield db
        finally:
            db.close()

    def _initialize(self):
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS web_sessions (
                token_hash TEXT PRIMARY KEY, csrf_hash TEXT NOT NULL, username TEXT NOT NULL,
                created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, revoked_at INTEGER)""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_web_sessions_expiry ON web_sessions(expires_at)")

    def authenticate(self, username: str, password: str):
        if not isinstance(username, str) or not isinstance(password, str):
            return None
        user = self.users.get(username)
        if user is None:
            _verify_password(password, _DUMMY_PASSWORD_HASH)
            return None
        if not _verify_password(password, user["password_hash"]):
            return None
        return WebIdentity(username, user["roles"], user["operator_id"])

    def create_session(self, identity: WebIdentity, *, now: int | None = None):
        now = int(time.time()) if now is None else int(now)
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        token_hash, csrf_hash = hashlib.sha256(token.encode()).hexdigest(), hashlib.sha256(csrf.encode()).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM web_sessions WHERE expires_at <= ?", (now,))
            db.execute("INSERT INTO web_sessions(token_hash,csrf_hash,username,created_at,expires_at,revoked_at) VALUES(?,?,?,?,?,NULL)", (token_hash, csrf_hash, identity.username, now, now + self.session_ttl_seconds))
            db.commit()
        return token, csrf

    def get_session(self, token: str | None, *, now: int | None = None):
        if not isinstance(token, str) or not 20 <= len(token) <= 256:
            return None
        now = int(time.time()) if now is None else int(now)
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with self._connect() as db:
            row = db.execute("SELECT username,csrf_hash,expires_at FROM web_sessions WHERE token_hash=? AND revoked_at IS NULL AND expires_at>?", (token_hash, now)).fetchone()
        if row is None or row["username"] not in self.users:
            return None
        user = self.users[row["username"]]
        return WebIdentity(row["username"], user["roles"], user["operator_id"]), row["csrf_hash"], row["expires_at"]

    def rotate_csrf(self, token: str | None):
        session = self.get_session(token)
        if session is None:
            return None
        csrf_token = secrets.token_urlsafe(32)
        csrf_hash = hashlib.sha256(csrf_token.encode()).hexdigest()
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with self._connect() as db:
            cursor = db.execute(
                "UPDATE web_sessions SET csrf_hash=? WHERE token_hash=? AND revoked_at IS NULL",
                (csrf_hash, token_hash),
            )
            if cursor.rowcount != 1:
                return None
        return session[0], csrf_token, session[2]

    def verify_csrf(self, session, supplied: str | None):
        if session is None or not isinstance(supplied, str) or not 20 <= len(supplied) <= 256:
            return False
        return hmac.compare_digest(hashlib.sha256(supplied.encode()).hexdigest(), session[1])

    def revoke_session(self, token: str | None, *, now: int | None = None):
        if not isinstance(token, str) or not 20 <= len(token) <= 256:
            return False
        now = int(time.time()) if now is None else int(now)
        with self._connect() as db:
            cursor = db.execute("UPDATE web_sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL", (now, hashlib.sha256(token.encode()).hexdigest()))
            return cursor.rowcount == 1
