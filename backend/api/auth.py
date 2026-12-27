"""Single-process owner authentication for the Paper API.

Secrets are supplied only through the server environment. This module never
logs password hashes, session secrets, cookies, or submitted passwords.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass


_HASH_RE = re.compile(r"^scrypt\$(\d+)\$(\d+)\$(\d+)\$([A-Za-z0-9_-]+)\$([A-Za-z0-9_-]+)$")
_MAX_LOGIN_CLIENTS = 10_000
_FAILURE_LIMIT = 5
_FAILURE_WINDOW_SECONDS = 900
_SESSION_TTL_SECONDS = 8 * 60 * 60
_MAX_SESSIONS = 8


class AuthenticationConfigurationError(ValueError):
    """Raised when production authentication configuration is missing or weak."""


@dataclass(frozen=True)
class PasswordHash:
    n: int
    r: int
    p: int
    salt: bytes
    digest: bytes


@dataclass(frozen=True)
class AuthSession:
    subject: str
    csrf_token: str
    expires_at: float


def _decode_b64url(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def parse_password_hash(encoded: str) -> PasswordHash:
    if not isinstance(encoded, str) or len(encoded) > 512:
        raise AuthenticationConfigurationError("AUTH_PASSWORD_HASH格式无效")
    match = _HASH_RE.fullmatch(encoded)
    if match is None:
        raise AuthenticationConfigurationError("AUTH_PASSWORD_HASH格式无效")
    n, r, p = (int(match.group(i)) for i in (1, 2, 3))
    try:
        salt = _decode_b64url(match.group(4))
        digest = _decode_b64url(match.group(5))
    except (ValueError, TypeError):
        raise AuthenticationConfigurationError("AUTH_PASSWORD_HASH编码无效") from None
    if n < 2**14 or n > 2**16 or n & (n - 1) or r != 8 or p != 1:
        raise AuthenticationConfigurationError("AUTH_PASSWORD_HASH参数不在允许范围")
    if len(salt) != 16 or len(digest) != 64:
        raise AuthenticationConfigurationError("AUTH_PASSWORD_HASH长度无效")
    return PasswordHash(n=n, r=r, p=p, salt=salt, digest=digest)


def load_auth_configuration(environ=None):
    env = os.environ if environ is None else environ
    encoded_hash = env.get("AUTH_PASSWORD_HASH", "")
    secret = env.get("AUTH_SESSION_SECRET", "")
    parsed = parse_password_hash(encoded_hash)
    if not isinstance(secret, str) or len(secret.encode("utf-8")) < 32:
        raise AuthenticationConfigurationError("AUTH_SESSION_SECRET长度不足")
    return parsed, secret.encode("utf-8")


def verify_password(password: str, parsed: PasswordHash) -> bool:
    if not isinstance(password, str) or not 1 <= len(password) <= 1024:
        return False
    try:
        candidate = hashlib.scrypt(
            password.encode("utf-8"),
            salt=parsed.salt,
            n=parsed.n,
            r=parsed.r,
            p=parsed.p,
            dklen=len(parsed.digest),
            maxmem=128 * 1024 * 1024,
        )
    except (ValueError, MemoryError):
        return False
    return hmac.compare_digest(candidate, parsed.digest)


class OwnerAuthManager:
    """Bounded in-memory sessions and per-client login throttling."""

    def __init__(self, password_hash: PasswordHash, session_secret: bytes, *,
                 clock=time.time, max_sessions=_MAX_SESSIONS):
        if len(session_secret) < 32:
            raise AuthenticationConfigurationError("会话密钥长度不足")
        self._password_hash = password_hash
        self._secret = bytes(session_secret)
        self._clock = clock
        self._max_sessions = max_sessions
        self._sessions = {}
        self._failures = {}
        self._lock = threading.RLock()

    @classmethod
    def from_env(cls, environ=None, **kwargs):
        password_hash, secret = load_auth_configuration(environ)
        return cls(password_hash, secret, **kwargs)

    def _token_key(self, token: str) -> str:
        return hmac.new(self._secret, token.encode("ascii"), hashlib.sha256).hexdigest()

    def _prune(self, now):
        expired = [key for key, session in self._sessions.items()
                   if session.expires_at <= now]
        for key in expired:
            self._sessions.pop(key, None)
        old_clients = [key for key, values in self._failures.items()
                       if not values or values[-1] <= now - _FAILURE_WINDOW_SECONDS]
        for key in old_clients:
            self._failures.pop(key, None)

    def _is_throttled(self, client_key, now):
        failures = self._failures.get(client_key, [])
        failures = [stamp for stamp in failures
                    if stamp > now - _FAILURE_WINDOW_SECONDS]
        self._failures[client_key] = failures
        return len(failures) >= _FAILURE_LIMIT

    def login(self, password: str, client_key: str):
        now = self._clock()
        with self._lock:
            self._prune(now)
            if client_key not in self._failures and len(self._failures) >= _MAX_LOGIN_CLIENTS:
                return None
            if self._is_throttled(client_key, now):
                return None
            if not verify_password(password, self._password_hash):
                self._failures.setdefault(client_key, []).append(now)
                return None
            self._failures.pop(client_key, None)
            if len(self._sessions) >= self._max_sessions:
                oldest = min(self._sessions, key=lambda key: self._sessions[key].expires_at)
                self._sessions.pop(oldest, None)
            token = secrets.token_urlsafe(32)
            csrf = secrets.token_urlsafe(32)
            self._sessions[self._token_key(token)] = AuthSession(
                subject="owner", csrf_token=csrf,
                expires_at=now + _SESSION_TTL_SECONDS,
            )
            return token, csrf, now + _SESSION_TTL_SECONDS

    def authenticate(self, token: str | None):
        if not isinstance(token, str) or not 20 <= len(token) <= 256:
            return None
        try:
            key = self._token_key(token)
        except UnicodeEncodeError:
            return None
        now = self._clock()
        with self._lock:
            self._prune(now)
            session = self._sessions.get(key)
            return session

    def logout(self, token: str | None):
        if not isinstance(token, str) or not 20 <= len(token) <= 256:
            return
        try:
            key = self._token_key(token)
        except UnicodeEncodeError:
            return
        with self._lock:
            self._sessions.pop(key, None)
