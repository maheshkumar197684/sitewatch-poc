"""Per-site API key authentication (key format `<site_id>.<secret>`)."""

import hashlib
import hmac
import logging
import secrets
import threading

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Header, HTTPException, Request

log = logging.getLogger(__name__)
_CACHE_MAX = 64
SERVICE_ACTOR = "service:enricher"  # audit actor for writes made with the service key
# `sitewatch new-enricher-key` makes secrets.token_urlsafe(32): always 43 characters. Any other
# length is refused before argon2 (cheap pre-filter against hashing floods).
SERVICE_KEY_LENGTH = 43


class SiteAuthenticator:
    def __init__(self, key_hashes: dict[str, str]) -> None:
        self._hashes = {sid: h for sid, h in key_hashes.items() if h}
        self._hasher = PasswordHasher()
        self._cache: dict[str, str] = {}
        self._lock = threading.Lock()

    def authenticate(self, key: str | None) -> str | None:
        """Return the site_id for a valid key, else None. Never logs the key."""
        if not key or "." not in key:
            return None
        site_id, secret = key.split(".", 1)
        if not site_id or not secret:
            return None
        stored = self._hashes.get(site_id)
        if stored is None:
            return None
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        with self._lock:
            cached = self._cache.get(digest)
        if cached is not None and hmac.compare_digest(cached, site_id):
            return site_id
        try:
            self._hasher.verify(stored, key)
        except (VerificationError, InvalidHashError):
            return None
        with self._lock:
            if len(self._cache) >= _CACHE_MAX:
                self._cache.pop(next(iter(self._cache)))
            self._cache[digest] = site_id
        return site_id


def require_site(request: Request, x_site_key: str | None = Header(default=None)) -> str:
    auth: SiteAuthenticator = request.app.state.authenticator
    site_id = auth.authenticate(x_site_key)
    if site_id is None:
        raise HTTPException(status_code=401, detail="invalid site key")
    return site_id


class ServiceAuthenticator:
    """The optional enricher's `X-Service-Key` (Task 14): one argon2 hash, no key id.

    A key of the wrong length is refused at once (configured or not). With no hash configured
    a well-formed key is refused after the same argon2 work as a wrong key (a dummy hash), so
    the answer and its timing say nothing about the configuration. A key
    that verified once is cached by its SHA-256 (as for site keys) so polling stays cheap.
    """

    def __init__(self, key_hash: str) -> None:
        self._hasher = PasswordHasher()
        self._configured = bool(key_hash)
        self._hash = key_hash or self._hasher.hash(secrets.token_urlsafe(32))
        self._verified: str | None = None
        self._lock = threading.Lock()

    def authenticate(self, key: str | None) -> bool:
        """Never logs the key."""
        if not key or len(key) != SERVICE_KEY_LENGTH:
            return False  # same answer whether or not a hash is configured
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        with self._lock:
            verified = self._verified
        if verified is not None and hmac.compare_digest(verified, digest):
            return True
        try:
            self._hasher.verify(self._hash, key)
        except (VerificationError, InvalidHashError):
            return False
        if not self._configured:
            return False
        with self._lock:
            self._verified = digest
        return True


def require_service(request: Request, x_service_key: str | None = Header(default=None)) -> str:
    auth: ServiceAuthenticator = request.app.state.service_auth
    if not auth.authenticate(x_service_key):
        raise HTTPException(status_code=401, detail="invalid service key")
    return SERVICE_ACTOR
