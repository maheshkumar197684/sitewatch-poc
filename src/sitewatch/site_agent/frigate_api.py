"""Fetches snapshots and clips from the local Frigate instance."""

import logging
from datetime import datetime, timedelta

import httpx

from sitewatch.logging_utils import redact_url

log = logging.getLogger(__name__)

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
        data = self._get(f"{self._base}/api/events/{event_id}/snapshot.jpg?bbox=1", 10.0)
        if data is None or data[:3] != b"\xff\xd8\xff":
            return None
        return data

    def clip(self, camera: str, start: datetime, end: datetime) -> bytes | None:
        win_start = start - _PAD
        win_end = min(end + _PAD, win_start + _MAX_WINDOW)
        url = (
            f"{self._base}/api/{camera}/start/{int(win_start.timestamp())}"
            f"/end/{int(win_end.timestamp())}/clip.mp4"
        )
        data = self._get(url, 60.0)
        if data is None or data[4:8] != b"ftyp":
            return None
        return data
