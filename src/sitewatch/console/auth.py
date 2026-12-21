"""Per-site API key authentication (key format `<site_id>.<secret>`)."""

import hashlib
import hmac
import logging
import threading

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Header, HTTPException, Request

log = logging.getLogger(__name__)
_CACHE_MAX = 64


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
