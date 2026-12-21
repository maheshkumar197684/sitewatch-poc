"""Operator sessions: signed cookies, password check, login rate limit, CSRF guard."""

import hmac
import threading
from collections import deque
from datetime import timedelta
from typing import Any, cast
from urllib.parse import urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import HTTPException, Request
from itsdangerous import BadData, URLSafeSerializer

from sitewatch.clock import Clock

COOKIE_NAME = "sitewatch_session"
SESSION_MAX_AGE = timedelta(hours=12)
MIN_SECRET_LENGTH = 32
RATE_LIMIT_ATTEMPTS = 5
RATE_LIMIT_WINDOW = timedelta(seconds=60)
_RATE_LIMIT_MAX_IPS = 1024


def require_secret(secret: str) -> str:
    if len(secret) < MIN_SECRET_LENGTH:
        raise ValueError(
            f"SITEWATCH_SESSION_SECRET must be set to at least {MIN_SECRET_LENGTH} characters"
        )
    return secret


class SessionManager:
    """Signs `{user, iat}` with the injected clock (not wall time), so expiry is testable."""

    def __init__(self, secret: str, clock: Clock) -> None:
        self._serializer = URLSafeSerializer(require_secret(secret), salt="sitewatch-session")
        self._clock = clock

    def issue(self, user: str) -> str:
        return self._serializer.dumps({"u": user, "iat": self._clock.now().timestamp()})

    def verify(self, token: str | None) -> str | None:
        if not token:
            return None
        try:
            payload = self._serializer.loads(token)
        except BadData:
            return None
        if not isinstance(payload, dict):
            return None
        data = cast("dict[str, Any]", payload)
        user, iat = data.get("u"), data.get("iat")
        if not isinstance(user, str) or not isinstance(iat, int | float):
            return None
        age = self._clock.now().timestamp() - iat
        if age < -60 or age > SESSION_MAX_AGE.total_seconds():
            return None
        return user


class CredentialChecker:
    """Constant-work operator check: argon2 always runs, even for an unknown user."""

    def __init__(self, user: str, password_hash: str) -> None:
        self._user = user.encode("utf-8")
        self._hash = password_hash
        self._hasher = PasswordHasher()
        self._dummy = self._hasher.hash("sitewatch-dummy-password")

    def check(self, user: str, password: str) -> bool:
        user_ok = bool(self._user) and hmac.compare_digest(user.encode("utf-8"), self._user)
        use_real = user_ok and bool(self._hash)
        try:
            self._hasher.verify(self._hash if use_real else self._dummy, password)
        except (VerificationError, InvalidHashError):
            return False
        return use_real


class LoginRateLimiter:
    """Sliding window of failed attempts per IP; in-memory with a bounded IP table."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._fails: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _prune(self, ip: str, now: float) -> deque[float]:
        q = self._fails.get(ip)
        if q is None:
            return deque()
        cutoff = now - RATE_LIMIT_WINDOW.total_seconds()
        while q and q[0] <= cutoff:
            q.popleft()
        if not q:
            del self._fails[ip]
            return deque()
        return q

    def blocked(self, ip: str) -> bool:
        with self._lock:
            return len(self._prune(ip, self._clock.now().timestamp())) >= RATE_LIMIT_ATTEMPTS

    def record_failure(self, ip: str) -> None:
        now = self._clock.now().timestamp()
        with self._lock:
            if len(self._fails) >= _RATE_LIMIT_MAX_IPS and ip not in self._fails:
                for known in list(self._fails):
                    self._prune(known, now)
                while len(self._fails) >= _RATE_LIMIT_MAX_IPS:
                    self._fails.pop(next(iter(self._fails)))  # oldest-inserted
            self._prune(ip, now)
            self._fails.setdefault(ip, deque()).append(now)


def csrf_guard(request: Request) -> None:
    """Reject cross-site state-changing requests. Absent Origin is allowed (SameSite=Strict)."""
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(status_code=403, detail="cross-site request rejected")
    origin = request.headers.get("origin")
    if origin is not None and urlsplit(origin).netloc != request.headers.get("host", ""):
        raise HTTPException(status_code=403, detail="origin mismatch")


def require_operator(request: Request) -> str:
    sessions: SessionManager = request.app.state.sessions
    user = sessions.verify(request.cookies.get(COOKIE_NAME))
    if user is None or user != request.app.state.settings.operator_user:
        raise HTTPException(status_code=401, detail="login required")
    return user
