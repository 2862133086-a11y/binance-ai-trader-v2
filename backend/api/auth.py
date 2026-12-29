"""Paper API authentication primitives. Standard-library only."""
import base64
import hashlib
import hmac
import re
import secrets
import threading
import time


def _decode(value):
    if not isinstance(value, str) or not value or len(value) > 512:
        raise ValueError("invalid credential encoding")
    if re.fullmatch(r"[0-9a-fA-F]+", value) and len(value) % 2 == 0:
        return bytes.fromhex(value)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("invalid credential encoding")
    decoded = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    if _encode(decoded) != value:
        raise ValueError("non-canonical credential encoding")
    return decoded


def _encode(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


class AuthManager:
    """Validates scrypt credentials and issues short-lived opaque sessions."""

    def __init__(self, password_hash, session_secret, *, session_ttl=28800, clock=None):
        self.password_hash = self._parse_hash(password_hash)
        if not isinstance(session_secret, str) or len(session_secret.encode("utf-8")) < 32:
            raise ValueError("AUTH_SESSION_SECRET must contain at least 32 bytes")
        if not isinstance(session_ttl, int) or not 300 <= session_ttl <= 86400:
            raise ValueError("session_ttl must be between 300 and 86400 seconds")
        self.secret = session_secret.encode("utf-8")
        self.session_ttl = session_ttl
        self.clock = clock or time.time
        self.sessions = {}
        self.sessions_lock = threading.Lock()
        self.max_sessions = 8

    @staticmethod
    def _parse_hash(encoded):
        if not isinstance(encoded, str):
            raise ValueError("invalid password hash")
        parts = encoded.split("$")
        if len(parts) != 6 or parts[0] != "scrypt":
            raise ValueError("unsupported password hash format")
        try:
            n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
            salt, digest = _decode(parts[4]), _decode(parts[5])
        except (ValueError, TypeError, OverflowError):
            raise ValueError("invalid password hash") from None
        if (n < 2**14 or n > 2**15 or n & (n - 1) or
                not 1 <= r <= 8 or not 1 <= p <= 2 or
                not 16 <= len(salt) <= 64 or not 32 <= len(digest) <= 64):
            raise ValueError("password hash parameters outside safe limits")
        return n, r, p, salt, digest

    def verify_password(self, password):
        if not isinstance(password, str) or not 1 <= len(password) <= 1024:
            return False
        n, r, p, salt, expected = self.password_hash
        try:
            actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n,
                                    r=r, p=p, dklen=len(expected), maxmem=64 * 1024 * 1024)
        except (ValueError, MemoryError, UnicodeError):
            return False
        return hmac.compare_digest(actual, expected)

    def create_session(self):
        now = int(self.clock())
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        lookup = hmac.new(self.secret, token.encode("ascii"), hashlib.sha256).hexdigest()
        with self.sessions_lock:
            self.sessions = {
                key: item for key, item in self.sessions.items()
                if item["expires"] > now
            }
            if len(self.sessions) >= self.max_sessions:
                oldest = min(self.sessions, key=lambda key: self.sessions[key]["expires"])
                del self.sessions[oldest]
            self.sessions[lookup] = {
                "expires": now + self.session_ttl,
                "csrf": csrf,
                "iat": now,
            }
        return token, csrf

    def verify_session(self, token):
        if (not isinstance(token, str) or not 40 <= len(token) <= 128
                or not re.fullmatch(r"[A-Za-z0-9_-]+", token)):
            return None
        lookup = hmac.new(self.secret, token.encode("ascii"), hashlib.sha256).hexdigest()
        now = int(self.clock())
        with self.sessions_lock:
            item = self.sessions.get(lookup)
            if item is None or item["expires"] <= now:
                self.sessions.pop(lookup, None)
                return None
            return {
                "nonce": lookup,
                "csrf": item["csrf"],
                "iat": item["iat"],
                "role": "owner",
            }

    def revoke_session(self, session):
        nonce = session.get("nonce") if isinstance(session, dict) else None
        if not isinstance(nonce, str):
            return False
        with self.sessions_lock:
            return self.sessions.pop(nonce, None) is not None

    @staticmethod
    def verify_csrf(session, supplied):
        expected = session.get("csrf", "") if isinstance(session, dict) else ""
        return (isinstance(expected, str) and 20 <= len(expected) <= 128 and
                isinstance(supplied, str) and 20 <= len(supplied) <= 128 and
                hmac.compare_digest(expected, supplied))


class LoginAttemptLimiter:
    """Bounded per-client failed-login lockout."""

    def __init__(self, *, max_failures=5, window_seconds=900, max_clients=10000,
                 clock=None):
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self.max_clients = max_clients
        self.clock = clock or time.monotonic
        self.failures = {}
        self.lock = threading.Lock()

    def allow_attempt(self, client):
        now = self.clock()
        key = client if isinstance(client, str) and client else "unknown"
        with self.lock:
            item = self.failures.get(key)
            if item is not None and now - item[1] >= self.window_seconds:
                del self.failures[key]
                item = None
            if item is not None and item[0] >= self.max_failures:
                return False, max(1, int(self.window_seconds - (now - item[1])))
            if item is None:
                if len(self.failures) >= self.max_clients:
                    oldest = min(self.failures, key=lambda k: self.failures[k][1])
                    del self.failures[oldest]
                self.failures[key] = (1, now)
            else:
                self.failures[key] = (item[0] + 1, item[1])
            return True, 0

    def succeeded(self, client):
        key = client if isinstance(client, str) and client else "unknown"
        with self.lock:
            self.failures.pop(key, None)
