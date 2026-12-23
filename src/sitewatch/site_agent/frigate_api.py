"""Fetches snapshots and clips from the local Frigate instance."""

import logging
import re
from datetime import datetime, timedelta
from urllib.parse import quote

import httpx

from sitewatch.logging_utils import redact_url

log = logging.getLogger(__name__)

_EVENT_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_CAMERA_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_PAD = timedelta(seconds=10)
_MAX_WINDOW = timedelta(seconds=30)


class FrigateMedia:
    def __init__(self, base_url: str, http: httpx.Client) -> None:
        self._base = base_url.rstrip("/")
        self._http = http

    def _get(self, url: str, timeout: float) -> bytes | None:
        try:
            resp = self._http.get(url, timeout=timeout)
        except httpx.HTTPError as exc:
            log.warning("frigate fetch failed for %s: %s", redact_url(url), type(exc).__name__)
            return None
        if resp.status_code != 200:
            log.warning("frigate returned %s for %s", resp.status_code, redact_url(url))
            return None
        return resp.content

    def snapshot(self, event_id: str) -> bytes | None:
        if not _EVENT_RE.match(event_id) or event_id in (".", ".."):
            log.warning("refusing snapshot fetch: invalid event id")
            return None
        data = self._get(
            f"{self._base}/api/events/{quote(event_id, safe='')}/snapshot.jpg?bbox=1", 10.0
        )
        if data is None or data[:3] != b"\xff\xd8\xff":
            return None
        return data

    def clip(self, camera: str, start: datetime, end: datetime) -> bytes | None:
        if not _CAMERA_RE.match(camera):
            log.warning("refusing clip fetch: invalid camera name")
            return None
        win_start = start - _PAD
        win_end = min(end + _PAD, win_start + _MAX_WINDOW)
        url = (
            f"{self._base}/api/{quote(camera, safe='')}/start/{int(win_start.timestamp())}"
            f"/end/{int(win_end.timestamp())}/clip.mp4"
        )
        data = self._get(url, 60.0)
        if data is None or data[4:8] != b"ftyp":
            return None
        return data

    def latest_frame(self, camera: str) -> bytes | None:
        """Latest JPEG (360 px high). Quiet: the caller throttles warnings."""
        if not _CAMERA_RE.match(camera):
            return None
        url = f"{self._base}/api/{quote(camera, safe='')}/latest.jpg?h=360"
        try:
            resp = self._http.get(url, timeout=5.0)
        except httpx.HTTPError as exc:
            log.debug("latest frame fetch failed for %s: %s", redact_url(url), type(exc).__name__)
            return None
        if resp.status_code != 200 or resp.content[:3] != b"\xff\xd8\xff":
            return None
        return resp.content
