"""Relays Frigate's latest frame per camera to the console's live endpoint.

Fast while the console reports a viewer, slow otherwise. Nothing is stored or queued: a failed
send is skipped and the next frame replaces it.
"""

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import quote

import httpx

from sitewatch.clock import Clock
from sitewatch.logging_utils import redact_url
from sitewatch.site_agent.config import SiteConfig

log = logging.getLogger(__name__)

_WARN_EVERY = timedelta(seconds=60)
_TICK_S = 0.5


@dataclass
class _SiteState:
    watching: bool = False
    last_cycle: datetime | None = None
    last_demand: datetime | None = None
    last_warn: datetime | None = None


class LiveRelay:
    def __init__(
        self,
        sites: Callable[[], Mapping[str, SiteConfig]],
        keys: Mapping[str, str],
        central_url: str,
        frames: Callable[[str], bytes | None],
        http: httpx.Client,
        clock: Clock,
        interval_s: float = 2.0,
        idle_interval_s: float = 30.0,
    ) -> None:
        self._sites = sites
        self._keys = keys
        self._base = central_url.rstrip("/")
        self._frames = frames
        self._http = http
        self._clock = clock
        self._fast = timedelta(seconds=interval_s)
        self._idle = timedelta(seconds=idle_interval_s)
        self._state: dict[str, _SiteState] = {}
        self._stop: threading.Event | None = None

    def _warn(self, site_id: str, st: _SiteState, now: datetime, msg: str) -> None:
        if st.last_warn is not None and now - st.last_warn < _WARN_EVERY:
            return
        st.last_warn = now
        log.warning("live relay (%s): %s", site_id, msg)

    def run_once(self) -> None:
        for site_id, site in self._sites().items():
            key = self._keys.get(site_id)
            if key is None:
                continue
            st = self._state.setdefault(site_id, _SiteState())
            try:
                self._site_pass(site_id, [c.name for c in site.cameras], key, st)
            except Exception:
                if self._stopping():
                    log.debug("live relay (%s): interrupted by shutdown", site_id)
                else:
                    log.exception("live relay (%s): unexpected error", site_id)

    def _stopping(self) -> bool:
        return self._stop is not None and self._stop.is_set()

    def _site_pass(self, site_id: str, cameras: list[str], key: str, st: _SiteState) -> None:
        now = self._clock.now()
        pace = self._fast if st.watching else self._idle
        if st.last_cycle is None or now - st.last_cycle >= pace:
            st.last_cycle = now
            st.last_demand = now
            sent = False
            for camera in cameras:
                ok, put = self._send(site_id, camera, key, st, now)
                sent = sent or put
                if not ok:
                    break
            if st.watching and not sent:
                # No reply updated `watching` (no frames at all): ask, so fast mode cannot stick.
                self._poll_demand(site_id, key, st, now)
        elif not st.watching and (st.last_demand is None or now - st.last_demand >= self._fast):
            st.last_demand = now
            self._poll_demand(site_id, key, st, now)

    def _send(
        self, site_id: str, camera: str, key: str, st: _SiteState, now: datetime
    ) -> tuple[bool, bool]:
        """Send one frame. Returns (carry on with this site's pass, a frame was accepted)."""
        frame = self._frames(camera)
        if frame is None:
            self._warn(site_id, st, now, f"no usable frame from Frigate for camera {camera!r}")
            return True, False
        url = f"{self._base}/api/v1/ingest/live/{quote(camera, safe='')}"
        try:
            resp = self._http.put(
                url, content=frame, headers={"X-Site-Key": key, "Content-Type": "image/jpeg"}
            )
        except httpx.HTTPError as exc:
            st.watching = False
            self._warn(site_id, st, now, f"send to {redact_url(url)} failed: {type(exc).__name__}")
            return False, False
        if resp.status_code != 200:
            st.watching = False
            self._warn(site_id, st, now, f"console returned {resp.status_code} for live frame")
            return resp.status_code in (413, 415, 422), False
        st.watching = _watching(resp)
        return True, True

    def _poll_demand(self, site_id: str, key: str, st: _SiteState, now: datetime) -> None:
        url = f"{self._base}/api/v1/ingest/live/demand"
        try:
            resp = self._http.get(url, headers={"X-Site-Key": key})
        except httpx.HTTPError as exc:
            self._warn(site_id, st, now, f"demand poll failed: {type(exc).__name__}")
            return
        if resp.status_code != 200:
            self._warn(site_id, st, now, f"console returned {resp.status_code} for demand poll")
            return
        st.watching = _watching(resp)

    def run(self, stop: threading.Event) -> None:
        self._stop = stop
        while not stop.is_set():
            try:
                self.run_once()
            except Exception:
                log.exception("live relay pass failed")
            stop.wait(_TICK_S)


def _watching(resp: httpx.Response) -> bool:
    try:
        body: object = resp.json()
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("watching") is True  # pyright: ignore[reportUnknownMemberType]
