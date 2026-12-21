"""SiteAgent: turns Frigate MQTT messages and 1 s ticks into outbox items.

Everything is driven by `handle_message` (MQTT thread), `tick` (every second) and
`reload` (file watcher). All three take an internal lock, so they can be called from
different threads. None of them ever raises: a bad message, a failing Frigate fetch or a
broken config file is logged and the agent keeps running.

Time: incident, motion and heartbeat timestamps come from each site's clock (a DemoClock
in demo mode). Frigate's recordings are in real time, so clip windows are shifted back by
the demo offset (measured against `real_clock`) before asking Frigate for a clip.
"""

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final, Literal, Protocol

from sitewatch.clock import Clock, SystemClock
from sitewatch.contracts import Heartbeat, IncidentUpsert, MotionTriggerBatch, Verdict
from sitewatch.site_agent.config import ConfigError, SiteConfig, load_sites
from sitewatch.site_agent.frigate_adapter import parse_camera_fps, parse_event_message, parse_motion
from sitewatch.site_agent.incidents import IncidentTracker
from sitewatch.site_agent.motion import MotionTriggerCounter
from sitewatch.site_agent.outbox import Outbox

log = logging.getLogger(__name__)

TOPICS: Final = ("frigate/events", "frigate/+/motion", "frigate/stats", "frigate/available")
HEARTBEAT_INTERVAL: Final = timedelta(seconds=30)
MOTION_FLUSH_INTERVAL: Final = timedelta(seconds=10)
STATS_MAX_AGE: Final = timedelta(seconds=90)
MAX_MEDIA_ATTEMPTS: Final = 3
_JSON: Final = "application/json"


class MediaSource(Protocol):
    """What the agent needs from Frigate's HTTP API (FrigateMedia satisfies it)."""

    def snapshot(self, event_id: str) -> bytes | None: ...

    def clip(self, camera: str, start: datetime, end: datetime) -> bytes | None: ...


class DuplicateCameraError(ValueError):
    """The same camera name is configured on two sites, so messages cannot be routed."""


def camera_map(sites: Mapping[str, SiteConfig]) -> dict[str, str]:
    """camera name -> site_id. Raises DuplicateCameraError if a camera is on two sites."""
    result: dict[str, str] = {}
    for site_id, site in sites.items():
        for camera in site.cameras:
            other = result.get(camera.name)
            if other is not None and other != site_id:
                raise DuplicateCameraError(
                    f"camera '{camera.name}' is configured on sites '{other}' and '{site_id}'"
                )
            result[camera.name] = site_id
    return result


@dataclass
class _Media:
    """Per-incident media capture state; evicted once snapshot and clip are both resolved."""

    site_id: str
    camera: str
    snapshot_event: str | None
    snapshot_attempts: int = 0
    snapshot_resolved: bool = False
    clip_window: tuple[datetime, datetime] | None = None
    clip_attempts: int = 0
    clip_resolved: bool = False


@dataclass
class _Site:
    config: SiteConfig
    clock: Clock
    tracker: IncidentTracker
    counter: MotionTriggerCounter
    config_error: str | None = None
    next_heartbeat: datetime | None = None
    next_motion_flush: datetime | None = None
    stats_at: datetime | None = None
    motion: dict[str, list[datetime]] = field(default_factory=dict[str, list[datetime]])


class SiteAgent:
    def __init__(
        self,
        sites: dict[str, SiteConfig],
        clocks: Mapping[str, Clock],
        outbox: Outbox,
        media: MediaSource,
        *,
        sites_dir: Path,
        templates_dir: Path,
        real_clock: Clock | None = None,
    ) -> None:
        missing = set(sites) - set(clocks)
        if missing:
            raise ValueError(f"no clock for sites: {sorted(missing)}")
        self._cameras = camera_map(sites)  # raises DuplicateCameraError
        self.outbox = outbox
        self._media_source = media
        self._sites_dir = sites_dir
        self._templates_dir = templates_dir
        self._real_clock: Clock = real_clock if real_clock is not None else SystemClock()
        self._lock = threading.RLock()
        self._sites: dict[str, _Site] = {
            site_id: _Site(
                config=site,
                clock=clocks[site_id],
                tracker=IncidentTracker(site, clocks[site_id]),
                counter=MotionTriggerCounter(),
            )
            for site_id, site in sites.items()
        }
        self._media: dict[str, _Media] = {}
        self._frigate_available = True
        self._fps: dict[str, float] = {}
        self._unknown_cameras: set[str] = set()
        self._restart_notice: tuple[frozenset[str], frozenset[str]] | None = None

    @property
    def sites(self) -> dict[str, SiteConfig]:
        """Current (last good) config per site."""
        return {site_id: s.config for site_id, s in self._sites.items()}

    @property
    def clocks(self) -> dict[str, Clock]:
        return {site_id: s.clock for site_id, s in self._sites.items()}

    # --- MQTT ----------------------------------------------------------------------------

    def handle_message(self, topic: str, payload: bytes) -> None:
        with self._lock:
            try:
                self._handle(topic, payload)
            except Exception:
                log.exception("error handling message on topic %r; ignored", topic[:200])

    def _handle(self, topic: str, payload: bytes) -> None:
        if topic == "frigate/events":
            self._on_event(payload)
        elif topic == "frigate/stats":
            self._fps = parse_camera_fps(payload)
            for site in self._sites.values():
                site.stats_at = site.clock.now()
        elif topic == "frigate/available":
            self._on_available(payload)
        elif topic.endswith("/motion"):
            signal = parse_motion(topic, payload)
            if signal is None:
                log.debug("ignoring unusable motion message on %r", topic[:200])
                return
            site = self._site_for(signal.camera)
            if site is None:
                return
            at = site.clock.now()
            if site.counter.on_motion(signal.camera, signal.active, at):
                site.motion.setdefault(signal.camera, []).append(at)
        else:
            log.debug("ignoring message on unexpected topic %r", topic[:200])

    def _on_event(self, payload: bytes) -> None:
        update = parse_event_message(payload)
        if update is None:
            return
        site = self._site_for(update.camera)
        if site is None:
            return
        for upsert in site.tracker.on_object(update):
            self._emit(site, upsert)

    def _on_available(self, payload: bytes) -> None:
        text = payload.decode("utf-8", errors="replace").strip()
        if text in ("online", "offline"):
            if (text == "online") != self._frigate_available:
                log.info("frigate is %s", text)
            self._frigate_available = text == "online"
        else:
            log.warning("ignoring unexpected frigate/available payload")

    def _site_for(self, camera: str) -> _Site | None:
        site_id = self._cameras.get(camera)
        if site_id is None:
            if camera not in self._unknown_cameras:
                self._unknown_cameras.add(camera)
                log.info("ignoring camera %r: it belongs to no configured site", camera[:100])
            return None
        return self._sites[site_id]

    # --- tick ----------------------------------------------------------------------------

    def tick(self) -> None:
        with self._lock:
            for site_id, site in self._sites.items():
                steps: tuple[tuple[str, Callable[[_Site], None]], ...] = (
                    ("incident tick", self._tick_incidents),
                    ("media capture", self._capture_media),
                    ("heartbeat", self._maybe_heartbeat),
                    ("motion flush", self._maybe_flush_motion),
                )
                for name, step in steps:
                    try:
                        step(site)
                    except Exception:
                        log.exception("%s failed for site %s", name, site_id)

    def _tick_incidents(self, site: _Site) -> None:
        for upsert in site.tracker.tick():
            self._emit(site, upsert)

    def _emit(self, site: _Site, upsert: IncidentUpsert) -> None:
        self._note_media(site, upsert)
        self.outbox.enqueue(
            "incident",
            upsert.incident_id,
            upsert.model_dump_json().encode(),
            _JSON,
            upsert.seq,
            site_id=site.config.site_id,
        )

    def _note_media(self, site: _Site, upsert: IncidentUpsert) -> None:
        if upsert.verdict is Verdict.DISMISSED:
            return
        media = self._media.get(upsert.incident_id)
        if media is None:
            event = upsert.frigate_event_ids[0] if upsert.frigate_event_ids else None
            media = _Media(
                site.config.site_id,
                upsert.camera,
                snapshot_event=event,
                snapshot_resolved=event is None,
            )
            self._media[upsert.incident_id] = media
        if upsert.ended_at is not None and media.clip_window is None:
            media.clip_window = (upsert.started_at, upsert.ended_at)

    def _capture_media(self, site: _Site) -> None:
        site_id = site.config.site_id
        for incident_id, media in list(self._media.items()):
            if media.site_id != site_id:
                continue
            if not media.snapshot_resolved and media.snapshot_event is not None:
                self._try_snapshot(site_id, incident_id, media, media.snapshot_event)
            if media.clip_window is not None and not media.clip_resolved:
                self._try_clip(site, incident_id, media, media.clip_window)
            if media.snapshot_resolved and media.clip_resolved:
                del self._media[incident_id]

    def _try_snapshot(self, site_id: str, incident_id: str, media: _Media, event: str) -> None:
        data = self._fetch("snapshot", lambda: self._media_source.snapshot(event))
        if data is not None:
            self.outbox.enqueue("snapshot", incident_id, data, "image/jpeg", site_id=site_id)
            media.snapshot_resolved = True
            return
        media.snapshot_attempts += 1
        if media.snapshot_attempts >= MAX_MEDIA_ATTEMPTS:
            log.warning(
                "giving up on snapshot for incident %s after %d tries",
                incident_id,
                MAX_MEDIA_ATTEMPTS,
            )
            media.snapshot_resolved = True

    def _try_clip(
        self, site: _Site, incident_id: str, media: _Media, window: tuple[datetime, datetime]
    ) -> None:
        start, end = (self._frigate_time(site.clock, t) for t in window)
        data = self._fetch("clip", lambda: self._media_source.clip(media.camera, start, end))
        if data is not None:
            self.outbox.enqueue("clip", incident_id, data, "video/mp4", site_id=site.config.site_id)
            media.clip_resolved = True
            return
        media.clip_attempts += 1
        if media.clip_attempts >= MAX_MEDIA_ATTEMPTS:
            log.warning(
                "giving up on clip for incident %s after %d tries", incident_id, MAX_MEDIA_ATTEMPTS
            )
            media.clip_resolved = True

    @staticmethod
    def _fetch(kind: Literal["snapshot", "clip"], get: Callable[[], bytes | None]) -> bytes | None:
        try:
            return get()
        except Exception:
            log.exception("unexpected error fetching %s from frigate", kind)
            return None

    def _frigate_time(self, clock: Clock, t: datetime) -> datetime:
        """Map a site-clock time to Frigate's real time (they differ only in demo mode)."""
        if getattr(clock, "is_demo", False):
            return t - (clock.now() - self._real_clock.now())
        return t

    def _maybe_heartbeat(self, site: _Site) -> None:
        now = site.clock.now()
        if site.next_heartbeat is not None and now < site.next_heartbeat:
            return
        self._send_heartbeat(site)
        site.next_heartbeat = now + HEARTBEAT_INTERVAL

    def _send_heartbeat(self, site: _Site) -> None:
        now = site.clock.now()
        fresh = site.stats_at is not None and now - site.stats_at <= STATS_MAX_AGE
        up = self._frigate_available and fresh
        cameras: dict[str, Literal["online", "offline"]] = {
            c.name: "online" if up and self._fps.get(c.name, 0.0) > 0 else "offline"
            for c in site.config.cameras
        }
        beat = Heartbeat(
            site_id=site.config.site_id,
            sent_at=now,
            cameras=cameras,
            config_version=site.config.config_version,
            config_error=site.config_error,
        )
        site_id = site.config.site_id
        self.outbox.enqueue(
            "heartbeat", site_id, beat.model_dump_json().encode(), _JSON, site_id=site_id
        )

    def _maybe_flush_motion(self, site: _Site) -> None:
        now = site.clock.now()
        if site.next_motion_flush is None:
            site.next_motion_flush = now + MOTION_FLUSH_INTERVAL
            return
        if now < site.next_motion_flush:
            return
        site_id = site.config.site_id
        for camera, times in list(site.motion.items()):
            if times:
                batch = MotionTriggerBatch(site_id=site_id, camera=camera, trigger_times=times)
                key = f"{site_id}:{camera}:{times[0].isoformat()}"
                body = batch.model_dump_json().encode()
                self.outbox.enqueue("motion", key, body, _JSON, site_id=site_id)
            del site.motion[camera]
        site.next_motion_flush = now + MOTION_FLUSH_INTERVAL

    # --- hot reload ------------------------------------------------------------------------

    def reload(self) -> None:
        with self._lock:
            try:
                self._reload()
            except Exception as exc:
                log.exception("unexpected error reloading config")
                self._set_error(f"unexpected error reloading config: {type(exc).__name__}: {exc}")
            for site_id, site in self._sites.items():
                try:
                    self._send_heartbeat(site)
                except Exception:
                    log.exception("heartbeat after reload failed for site %s", site_id)

    def _reload(self) -> None:
        try:
            loaded = load_sites(self._sites_dir, self._templates_dir)
            current = set(self._sites)
            kept = {site_id: cfg for site_id, cfg in loaded.items() if site_id in current}
            cameras = camera_map({**self.sites, **kept})
        except (ConfigError, DuplicateCameraError) as exc:
            log.error("config reload failed, keeping the last good config: %s", exc)
            self._set_error(str(exc))
            return
        self._notice_site_set_change(frozenset(loaded) - current, frozenset(current - set(loaded)))
        for site_id, cfg in kept.items():
            site = self._sites[site_id]
            if cfg.config_version != site.config.config_version:
                log.info("site %s config now version %s", site_id, cfg.config_version)
                site.tracker.update_site(cfg)
                site.config = cfg
        self._cameras = cameras
        self._set_error(None)

    def _notice_site_set_change(self, added: frozenset[str], removed: frozenset[str]) -> None:
        if not added and not removed:
            self._restart_notice = None
            return
        if self._restart_notice == (added, removed):
            return
        self._restart_notice = (added, removed)
        log.warning(
            "sites added %s / removed %s: restart required; running with the existing sites",
            sorted(added),
            sorted(removed),
        )

    def _set_error(self, error: str | None) -> None:
        for site in self._sites.values():
            site.config_error = error
